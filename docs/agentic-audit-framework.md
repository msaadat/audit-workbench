# A general-purpose agentic framework for auditing

Audit Workbench today is a strong but single-shaped product: an RCM-driven
controls audit with an exploratory data-analysis branch and a document
pipeline beside it. This document sets out where it could go next — a
general-purpose audit agent over a working folder, with audit methodologies
declared as data and capabilities that auditors can extend themselves — and
sketches an architecture that gets there without giving up the properties
that make the current product trustworthy.

It is a brainstorm and direction document, not an implementation plan. It
collects the discussion that followed [tool-loop-evaluation.md](tool-loop-evaluation.md):
skills, connectors, a working folder, non-RCM audit types, and a backlog of
capability ideas. Every file path below is under `backend/app/` unless it says
otherwise.

## Vision

An auditor opens an engagement and works with an agent over a folder of
engagement files. The agent can read and write anything an auditor would
handle — spreadsheets, Word documents, PDFs, recordings, transcripts, data
extracts — and connect to the client's data sources. It can run the firm's
audit methodologies end to end, or do one bounded thing on request: draft a
checklist from a policy, run a gap analysis against a regulation, transcribe a
walkthrough and pull out the controls. When the firm needs something the
product does not do, an auditor describes it, the agent helps write it as a
*skill*, the auditor tries it on a sample and saves it, and from then on it is
one more thing the agent can do.

A controls audit with an RCM, a branch-visit checklist audit, a regulatory gap
assessment and a data-analytics review are all the same product: different
methodologies over the same folder, the same evidence model, the same findings
register and the same report.

Throughout, the computation stays local and exact, every file says where it
came from and whether it is still current, and a person signs off what the
agent drafted.

## Objectives

1. **One working folder.** Every input and every generated artifact is a file
   in the engagement folder, visible and navigable as such. The agent can
   create, read and revise files, not only the artifact types the code
   anticipates.
2. **Methodology as data.** Audits that do not use an RCM — checklist audits,
   branch visits, regulatory compliance reviews, gap assessments,
   investigations — run on the same core without code paths of their own.
3. **Extensible by auditors.** An auditor can create a skill (with the agent's
   help), test it on a sample, version it and reuse it across engagements,
   without a developer.
4. **Modular document analysis.** Extraction, chunking, transcription,
   citation binding and budgeting become shared machinery that any skill can
   use, rather than one fixed narrative analysis.
5. **Open to data.** Connectors bring ERP extracts, document repositories and
   GRC data into the folder; the agent reads and writes Excel and Word.
6. **No loss of rigour.** Strict artifact contracts, the context boundary,
   provenance, revisioned writes, replay and human sign-off hold for every
   file, including ones the agent created ad hoc.

## Where the product is today

The constraints this document addresses, as they stand in the code:

- **The workspace layout is the data model.** A workspace is a fixed set of
  typed directories — `Planning/RCM`, `DataTests`, `DocTests`, `Findings`,
  `CycleRulesets`, `DocumentSchemas`, `WorkingPapers`, `Reports` and so on —
  plus a handful of singleton objects in `workspaces._ARTIFACT_OBJECTS`. There
  is nowhere for a file of a kind the code did not anticipate.
- **Pages are per artifact type.** Inputs are listed under Documents and Data;
  each generated artifact has its own page. There is no way for the agent to
  produce "a checklist" or "a meeting transcript" and put it somewhere.
- **The audit is one graph.** `agent/workflows/audit.py` declares one 36-step
  lifecycle in which the RCM sits in the middle: findings, roll-ups, working
  papers and the report all reach back to RCM rows. A checklist-only audit has
  no RCM and therefore no path through the product.
- **Document analysis is hard-coded.** `agent/workers/documents.py` carries
  fixed map, merge and reduce prompts (`CHUNK_SYSTEM`, `GROUP_MERGE_SYSTEM`,
  `REDUCTION_SYSTEM`) producing one output: a cited narrative.
- **The extension points that exist are unused.** Editable templates
  (`templates/*.md`) already define what an APM, finding or report must say,
  and knowledge packs (`methodology.py`) are versioned, scoped to a workspace
  or reusable across an auditor's engagements, and declared as a context source
  for planning and test generation. No workspace has a `KnowledgePacks` folder,
  and the methodology source was empty on every recorded test-generation call.
- **The steering loop has no field record.** `AgentLoop` exists and is wired,
  but has zero recorded runs; every recorded run went through the workflow
  engine.

## Design principles

- **The agent routes; capabilities execute.** The agent decides *what* to do —
  which capability or skill, over which inputs — in one or two turns. The work
  itself runs as a declared, bounded pipeline with a validator. This plays to
  what the evaluation found the current providers do reliably (single bounded
  calls with repair) and keeps long tool loops for the few tasks that need them.
- **General composition, strict types.** The current quality comes from tight
  contracts: validators that know what an RCM row, a test and a finding are.
  Generality belongs in how pieces are composed, not in erasing the types.
  Generic files are for what genuinely has no type.
- **Compute locally, send the result.** The context boundary in `AGENTS.md`
  applies unchanged: rows are computed over in Polars, and a model sees
  results, schemas and bounded, declared exceptions.
- **Provenance on everything.** Every file records who or what produced it,
  from which inputs, at which versions.
- **People sign off.** An agent-drafted file is a draft until a person has
  reviewed it, and the record says who and when.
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

**Everything is a file; some files have kinds.** Each file in the engagement
folder carries:

| Field | Meaning |
|---|---|
| content | Markdown, xlsx, docx, PDF, audio, image, a table, or a structured record |
| `kind` | `apm`, `rcm`, `checklist`, `transcript`, `finding`, `memo`, … or `generic`. The kind decides the schema, the viewer/editor, and how a model may see the file |
| `produced_by` | a person, or a run with the capability or skill and its version |
| `derived_from` | the inputs it was made from, each as `{ref, sha}` |
| `revision` | the optimistic-concurrency revision, as workspace writes have now |
| sign-off | prepared by, reviewed by, when, and whether the content changed since |

What this gives:

- **The agent can create any file.** "Make a checklist from this policy"
  writes `Fieldwork/Branch visit checklist` (kind `checklist`). "Transcribe this
  meeting" keeps the recording and writes `Meetings/2026-12-03 CFO
  interview.md` (kind `transcript`), whose `derived_from` names the recording.
- **Pages become viewers.** The APM page is the viewer for kind `apm`, the RCM
  grid the viewer for kind `rcm`; an unknown kind gets a generic viewer.
  Navigation is the folder plus the engagement record, rather than one page per
  artifact type.
- **Staleness becomes generic.** If every derived file records the hash of each
  input, "this checklist was generated from version 2 of the policy, and
  version 3 is now in the folder" works for every kind. Today each capability
  writes its own `readiness()` staleness logic; most of that reduces to a
  shared rule, with capability-specific readiness kept where a kind needs more.
- **References are addresses.** The ref grammar the agent already uses
  (`rcm:RCM-A52EC3#criteria`, `doctest:…`, `planning:apm`) becomes the address
  of anything in the folder.

**Bundles: shown as one file, stored as records.** Some artifacts are one file
to the auditor but many records underneath, and must stay that way. The RCM is
the clearest case:

- **Stored** as it is now — one JSON record per row — because each row has its
  own identity, its own revision, its own `test_refs`, and other artifacts cite
  a single row's criteria. Per-row records are also what keep concurrent edits
  and partial revisions (`planning.rcm_revised`) safe.
- **Shown** in the folder as a single item, "Risk and control matrix", opening
  in the grid.
- **Exported** as one Excel workbook, and importable from one.

Findings, tests, observations and document schemas are bundles of the same
kind. The storage under the folder changes little: the per-record sidecars stay
where they are; what is new is the folder namespace over them, the shared
metadata, and free files beside them.

**The context boundary travels with the kind.** A kind declares how a model
may see a file: a table is never sent as rows; a document goes through the
bounded document context; a memo may be read whole; a recording is never sent,
only its transcript. A file the agent creates inherits its kind's rule, so
"everything is a file" never turns into "paste the file into the prompt".

### 2. A common audit object model

This is the change that makes non-RCM audits possible. Today the chain is
fixed — risk → control → test → result → finding — with the RCM row at the
centre. Generalised, every audit type is made of the same few objects:

| Object | Controls audit (today) | Branch or regulatory checklist | Compliance gap assessment |
|---|---|---|---|
| **Criterion** — what should be true | control objective in an RCM row | checklist item | regulation clause |
| **Procedure** — how it is checked | data test, document test, cycle vouching | inspection, question, photo, sample | mapping a clause to policy passages |
| **Result** — per item | test run and its exceptions | response (yes / no / n/a) with evidence | covered / partial / missing |
| **Evidence** | rows, document pages | photos, documents, interview notes | policy citations |
| **Observation → finding** | same | same | same |
| **Report** | same | same | same |

The RCM becomes *one way of producing criteria and procedures*; a checklist is
another; a regulation register is a third. Everything downstream of procedures
— results, observations, findings, sign-off, the report, the engagement record
— is shared and references a procedure, never an RCM row directly.

The single most important refactor is therefore: **findings, roll-ups and the
report depend on procedures and results, not on RCM rows.** With that in place
a checklist audit reuses roughly two-thirds of the product unchanged.

RCM-specific machinery — the cycle design, the cycle ruleset, cycle vouching,
the matrix's revision and retirement records — stays, as capabilities of the
controls-audit methodology rather than as the spine of every audit.

Section 4 gives this model its concrete form: the `criteria` role, which the
RCM, a checklist and a requirement mapping each provide, and which findings
depend on.

### 3. Capabilities and skills

A **capability** is: declared inputs, a bounded model call or a local
computation, a validated output file, and provenance. There are two ways to
write one, and one way to run them:

- **Built-in capabilities** are written in code with strict validators — the
  APM, the cycle, the RCM, test generation, findings, the report. They keep
  their current worker/executor contracts.
- **Skills** are declared by auditors and run in generic modes. Document
  analysis is not one of them: it stays the shared built-in pipeline that reads
  every document once into durable section notes, and skills that work on
  documents read those notes.

Both go through the same scheduler, budgets, context resolver, manifests,
proposal sidecars, receipts and replay.

#### What a skill is

A folder, much as in coding agents:

- **`SKILL.md`** — frontmatter (name, description, declared inputs, output
  kind, run mode) and the instructions in plain language. The description is
  what the agent matches a request against.
- **An output schema** — for example checklist rows
  (`item | requirement | evidence expected | citation`) or gap rows
  (`clause | status | evidence | citation | gap`).
- **An optional script** — Python run through `sandbox.run`, for table or
  Excel transforms.
- **An example** — one sample input and its accepted output, kept as a
  regression check the author can rerun after any edit.

#### Run modes

| Mode | Shape | Examples |
|---|---|---|
| `single` | one call over a bounded input | summarise a contract, draft an interview plan |
| `over_notes` | one reduction per document (or per section group) over its section notes, filtered to the fields the skill names | checklist from a policy, obligation register, roles and responsibilities matrix |
| `script` | sandboxed Polars / Python, no model | reshape an Excel extract, reconcile two files |
| `agentic` | a tool loop | open-ended investigation — only once a model has shown it can do this reliably |

The first three cover nearly everything an auditor would write, and none of
them needs a long tool loop. There is deliberately no mode that lets a skill
supply its own map prompt (next section).

#### Document skills read section notes

The first draft of this section had each document skill supply its own map
prompt to the document pipeline. That would read every section once per skill,
pay for it each time, and give each skill its own list of obligations with its
own citations. Step 3.3 of
[document-analysis-implementation-plan.md](document-analysis-implementation-plan.md)
(stage F, done) removes the need: the map step writes one durable, typed note
per section through the `documents.section_note` executor, under
`Documents/.analysis/<id>/sections/`, keyed by the section's text hash and
reused across runs. Each note holds `requirements` (actor, action, timing or
frequency, threshold, evidence expected, citation IDs), `purpose`, defined
terms, roles, cross-references, exceptions and governance.

So the map is shared and typed, and skills are reductions over it:

- **Checklist from a policy** reads the policy's `requirements` and writes
  checklist rows (`item | requirement | evidence expected | citation`). The
  rows' citations are the notes' citation IDs, which already resolve against
  the stored page Markdown. Each note's `evidence_expected` was added for this
  reader, so the reduction states what the text names rather than guessing it.
  A policy that has not changed costs one reduction call, not a re-read.
- **Gap analysis against a regulation** is phase 5 of the same plan (stage I,
  `documents.requirements_mapped`): one bounded call per requirement over
  retrieved policy and procedure clauses, judging covered, partly covered or
  not found, with citations to both sides. It is built and done as a
  capability, not a skill, and produces the `requirement_mapping` kind. A "gap
  analysis" skill reuses its result rather than re-deriving it. Its summary
  states its coverage (`total_requirements`, `judged`, `pending`, `complete`)
  for the same reason `rows_withheld` exists: a partial gap analysis that reads
  as complete is worse than none.

What a note does not carry, a skill cannot invent from it: if checklist rows
need a field stage F's note schema lacks, the schema is widened there, once, for
every reader.

Extraction, transcription, outlines, section units, citation binding,
budgeting and coverage reporting stay the shared document layer under all of
it.

#### Writing a skill with the agent

Skills are user-authored, with the agent's help — not self-modifying agent
behaviour. For "generate a skill for checklist generation":

1. The agent drafts `SKILL.md` and the output schema, and asks for a sample
   document.
2. It runs the draft on the sample and shows the result.
3. The auditor adjusts the instructions or the schema, reruns, and saves.
4. Saving freezes a version identified by its hash and keeps the accepted
   output as the skill's example.

Skills live at workspace scope or reusable across an auditor's engagements,
the scoping `methodology.py` already implements for knowledge packs. Every
output records the skill version that produced it.

Two rules keep this safe:

- **A skill declares its inputs; it cannot widen its own access.** The context
  resolver still decides what reaches the model. No skill reaches
  `table_rows`, and skill scripts run in the existing sandbox.
- **Sharing beyond one auditor is a publishing step.** In multi-user mode a
  skill offered to other users goes through an admin review.

#### Knowledge, as distinct from procedure

Not every reusable piece is a procedure. Firm methodology, industry risk
libraries and cycle guidance ("in procurement, test the approval matrix at its
own grain") are *knowledge* that built-in capabilities read. That slot already
exists — the `methodology` context source — and is empty. Filling it is the
cheapest improvement in this document and needs no framework.

### 4. Files define the graph

The first draft of this section made a **methodology** a separate declaration:
artifact kinds, a playbook graph, templates and phases. Since then the file
model has given every work product a kind, provenance and currency, and
requirement mapping has become a capability of its own. Together they point to
something simpler: **the files an engagement holds define its graph.** An
engagement with an RCM is a controls audit. One with a checklist and no RCM is
a checklist audit. One with a requirement mapping is a compliance gap
assessment. A methodology is then just a starter set of files.

#### What already exists

Much of a file type is already declared:

| What a file type needs | Where it is today |
|---|---|
| Identity, storage, one file or many records, viewer, how a model may see it | `artifact_kinds.ArtifactKind` — 26 kinds, `requirement_mapping` among them |
| Which capability writes it | `Capability.produces` (`documents.requirements_mapped` produces `requirement_mapping`) |
| What it was made from, and whether that has moved | `artifact_provenance` (`derived_from`) and `artifact_currency` |
| A parent that never makes it stale | `artifact_kinds.LIVE_REFS` (the memorandum) |
| Being redone when it is named | `Capability.redoes_named` |

#### What is added: needs, roles and producers

**Each file type declares what its content needs; each capability keeps what
its generator reads.** These are two different things, and the first draft of
this sketch mixed them (decided 4 December 2026):

- **Content needs** are what a file cannot be valid without, however it was
  made. A finding needs at least one criteria item with a result; a test needs
  a criteria item; a report needs the findings register and the criteria files
  it reports on. They belong on the file type.
- **Production inputs** are what a generator reads: the RCM generator reads
  the memorandum, the cycle and the document schemas. They already exist, as a
  capability's `depends_on` and its context preset, and they stay there.

The difference shows when an auditor imports an RCM workbook. That RCM has no
memorandum behind it. Were "the RCM needs the memorandum" on the file type,
"make the report current" would either refuse or regenerate the RCM it was
handed. With the split, the imported RCM meets the content need, carries no
stamped parents, and is left alone. A sketch, not a final API:

```python
FileType("rcm",
    provides=("criteria",),
    produced_by="planning.rcm_ready", revised_by="planning.rcm_revised",
    imports=("xlsx",), exports=("xlsx",), signoff="review")
    # what the generator reads stays on planning.rcm_ready

FileType("finding",
    needs=(Need(role="criteria", min=1, with_results=True),), ...)

FileType("report",
    needs=(Need("finding"), Need(role="criteria", min=1)), ...)
```

A need carries only what the declaration has to say:

- **Role or kind.** What satisfies it (below).
- **Required or optional.** The EDA memo informs the memorandum but is not a
  dependency of it.
- **Cardinality.** One, or several.

**Staleness is not declared.** It comes from what an artifact actually
recorded — its `derived_from` stamp — through `artifact_currency`, as chunk 1d
built it, not from what its type usually needs. The one exception, a parent
that never holds anything stale, is already a property of the parent:
`artifact_kinds.LIVE_REFS`, the memorandum.

**Needs name roles, not only kinds.** "Findings depend on the RCM or the
checklist" is general only if both satisfy the same interface. Otherwise the
RCM-specific code moves into a switch statement and nothing is gained. So a
findings register needs a **`criteria` source**: something whose items each
have an id, a criterion, the procedures that test it, and a result. That
interface is the object model of section 2 made concrete. Three kinds provide
it:

| Provider | Criterion | Procedure | Result |
|---|---|---|---|
| RCM | control objective of a row | data, document and cycle tests | test results rolled up per row |
| Checklist | checklist item | the item itself, or linked tests | the auditor's response and evidence |
| Requirement mapping | regulation requirement | mapping to policy and procedure clauses | covered, partly covered or not found |

The third row is a bonus, and the best test of the abstraction: a compliance
gap assessment flows into findings and the report with no code of its own.

**A file is satisfied however it was made.** A need is met by a current file of
the right kind, whether a capability generated it, the auditor imported it from
a workbook, or someone wrote it by hand. Today generation is assumed. Under
this model, importing an existing RCM meets "RCM needed" and generates nothing.

#### Two graphs, kept apart

- **The file graph** is what the auditor sees: around ten nodes, such as the
  memorandum, the RCM (with its cycle and ruleset), a checklist, a requirement
  mapping, the EDA memo, tests, findings and the report.
- **The capability graph** is how each file is made: today's 37 audit
  capabilities, `documents.text_ready` through `schemas_stamped` among them.

A file type names its producing capability, and the steps beneath it stay in
code. Document schemas, chunk analyses and section notes are internal and do
not become files in the graph. The test for what counts as a file: something
an auditor would recognise, review and sign off.

To keep one source of truth, the edges between producing capabilities of
different files follow from the file graph. A startup test checks that the two
agree, as the capability registries are already checked against their
workflows.

#### Decisions this design makes

- **Instances, not only kinds.** Today each kind is held at most once per
  engagement. Five branch visits are five checklists, and two cycles may be two
  RCMs. The type graph is therefore a template, and the engagement graph links
  instances: *this* findings register draws on *these* checklists. That
  answers the workstream question more simply than before: a workstream is a
  subgraph of instances. What an instance is, and which kinds have them, is
  under "File identity" below.
- **Ambiguity needs a choice.** "Produce the report" when the engagement holds
  neither an RCM nor a checklist cannot be resolved from the graph alone. The
  engagement keeps a small declaration of which criteria sources it uses,
  chosen at creation from a template or asked for by the agent: once there are
  instances, the list of criteria file ids its findings register and report
  draw on. That declaration is all that is left of "methodology".
- **Where checklist responses live.** In the RCM world results sit on separate
  test files. A checklist item is often its own procedure, answered inline. The
  `criteria` interface allows both: results reached through linked procedures,
  or held on the item.
- **Kinds stay in code, for now.** A kind carries contracts — validators, the
  criteria interface, import columns, what sign-off means. Skills produce
  *instances* of existing kinds (a checklist skill writes a `checklist` file)
  or generic files. Kinds declared by auditors can come once the interface has
  held for three providers.
- **Import and export live on the kind.** Each kind declares its workbook
  layout, the columns it reads and writes. For checklist audits this matters
  most: firms already keep their checklists in Excel, and importing one should
  create a checklist file in one step.
- **Sign-off stays per kind.** Confirming a finding and reviewing an RCM row
  are different acts, and chunk 1e's adapters keep the difference rather than
  flatten it.
- **The engagement record follows the file graph.** Its phases are the file
  graph's layers, so a checklist audit shows checklist, fieldwork, findings and
  report rather than an empty RCM phase.

#### File identity (decided 4 December 2026)

**Only some kinds have more than one file per engagement:** those where the
auditor genuinely holds several.

| Several per engagement | One per engagement |
|---|---|
| RCM — one per cycle | memorandum and planning context |
| checklist — one per visit or inspection | findings register |
| requirement mapping — one per regulation (already stored one per basis) | |
| EDA memo — one per scope of data analysed | |
| report — later, perhaps a letter per branch | |

The findings register stays single: findings span sources, and one register
drawing on several criteria files is simpler than several registers.

**An RCM file is its cycle, its ruleset and its rows together.** The rows are
written against the cycle's step names and the ruleset is bound to that cycle,
so a second cycle without its own matrix, or a matrix without its cycle, is
incoherent. The unit an auditor reviews and signs off is the three together,
and that is the instance.

**Records keep their ids and gain a file id.** Row, finding and test ids are
already unique across the workspace (`RCM-1A2B3C`, `F-…`, `DAT-…`), so a ref
such as `rcm:RCM-1A2B3C` does not change. What is added:

- **Membership.** Each record of a multi-instance kind carries a `file_id`.
- **The instance's own record.** A small container record per instance holds
  its title, scope, sign-off and provenance, beside the kind's records.
- **A default instance.** A record with no `file_id` belongs to its kind's
  default instance. Existing workspaces therefore keep working as they are,
  and so do the roughly 500 references to `rcm_id` and `rcm_refs` in the code.
  Code that reads "the RCM" reads "the RCM files in scope", which for every
  existing workspace is the default one.
- **Currency from the records.** A bundle file is current when its records
  are, which the per-record stamps of chunk 1c already give. The container
  carries sign-off, not a stamp of its own.

**Links run through items, not files.** A finding cites a criteria item — an
RCM row, a checklist item, a requirement — and the item knows its file. Tests
attach to items too, so tests need no instances of their own: they are
procedures under items, not files.

**Several EDA memos.** A memo is written over a scope of tables, and an
engagement may want more than one: one per cycle's data, or a second after new
extracts arrive. The memo used to be one object (`Analyses/.summary.json`, the
`analysis_summary` kind with the single id `current`), and the memorandum's
*Data analytics performed* section spliced "the memo" in. With several, each
memo records the scope it covers, and the memorandum draws on the memos
rather than on one. Built in 4a′ (below): a run's tables pick its memo, and
the memorandum takes every memo, one subsection each.

#### Building it incrementally: generic files first, then each kind

The file infrastructure is built generically first, and the special kinds join
it one at a time (decided 4 December 2026). What makes that safe is keeping
**becoming a file** apart from **moving storage**.

**The generic file layer** is the `Files` collection that chunk 1f started and
skill outputs already land in, grown into the general mechanism:

- **A file record** — id, kind, title, scope, provenance, sign-off and
  revision.
- **Three kinds of content** — inline (JSON or a table, as today's free files),
  a blob (xlsx, docx, PDF), or a set of records in a kind's own store, each
  carrying the file's id.
- **One way to reach any file** — the `file:<id>` ref, one listing,
  `get_artifact`, and currency from provenance, the same for every file.
- **A table of per-kind hooks** — viewer, workbook import and export layout,
  what sign-off means — that each kind fills in for itself.

**Where a native file is stored (decided 4 December 2026).** Not as a record
in a collection, and not as a container pointing at content kept elsewhere:

- **The content is a real file** under `Files/`, in a folder tree an auditor
  would recognise — `Files/Analysis/EDA – procurement.md`,
  `Files/Requirements/SBP C6 vs policy.json`, a skill's table as `.csv`. It
  opens in an editor or Excel, and an agent can read and write it with ordinary
  file tools.
- **The metadata is a row** in a `files` table of the workspace database
  (`workspace.sqlite`, below): stable id, path, kind, title, scope, provenance,
  sign-off, content hash, created and updated. The id is the identity and the
  path only presentation, so renaming or moving a file breaks no reference, and
  nothing reads meaning from a path.
- **A record set is still records.** RCM rows, findings and tests keep one
  record each — their own identity, revision and links — and appear as files
  whose content is their set of records. A workbook such as `RCM.xlsx` is an
  export, not the storage.
- **A content file and its row agree.** The content is written to a temporary
  file, the row committed with its new hash and path, then the file renamed. On
  opening a workspace a row whose hash no longer matches its file is
  reconciled: an edit made outside the app is recorded as a person's edit,
  never passed over by provenance and currency.

**The workspace database (decided 4 December 2026).** `workspace.json` becomes
`workspace.sqlite`, one database per workspace holding:

- **the manifest** — identity, the revision and settings such as
  `status_store` as one row; `tables` and `joins` as tables of their own;
- **`files`** — one row per native file, as above;
- ~~later, the artifact-index cache keyed by revision~~ — built in memory
  instead (5 December 2026; see the fifth part below). The backend
  performance review measured parsing as cheap — `workspace.json` is 1–3 KB
  and its parses cost microseconds — and recomputation as the cost: the
  artifact index is rebuilt from every sidecar on each `get_artifact` and
  listing (90–110 ms on procurement), and readiness sweeps take 237–441 ms.
  Measured again, the index's cost is Document Test hydration, which reads
  files written outside the revision, so a revision key would serve stale
  entries; and the sound key, the signature of every file, signs
  `workspace.sqlite` itself, so a cache written into it would invalidate
  itself and every other cached projection.

One database rather than a separate files database because of the revision:
every write is checked against it, and a native file's row and the revision
bump then commit in one transaction instead of in two stores that cannot be
made atomic. `telemetry.db` stays separate — losing it costs history, while
losing this database would cost the engagement — and checkpoints capture it
through SQLite's backup API, not by copying a live file.

It is a change to core persistence: `workspace.json` is named 46 times across
11 modules (registry reconcile, checkpoints, the transaction journal, stage
status, the revision read in `main.py`, the test stores, two routes) and in 10
test files. So it is its own chunk, made safe three ways:

- **Migrated on open.** A workspace with `workspace.json` and no
  `workspace.sqlite` is imported once under the write lock; the JSON is kept as
  a read-only backup, not deleted.
- **One accessor.** Every manifest read and write goes through `workspaces.py`,
  and a test fails if another module opens `workspace.sqlite`, as
  `test_tenancy` does for the data root.
- **An export.** SQLite is an open format, but a JSON export keeps "readable
  without the app" true for the manifest as it is for content files.

**Each special kind then joins in up to two steps:**

1. **Projected.** An adapter presents the kind's existing storage as a file:
   listed, addressable as `file:<id>`, stamped and assessed for currency, with
   nothing moved on disk. This is how the artifact index already presents RCM
   rows. For a kind held once per engagement it is the final state.
2. **Native.** Only for a kind that needs several instances: its records move
   under file containers, and a record with no `file_id` falls into the kind's
   default file.

| Order | Kind | Steps | Why here |
|---|---|---|---|
| 1 | Generic files and skill outputs | native | already there |
| 2 | EDA memo | projected, then native | one object today, few readers (its page, the memorandum's splice, its own readiness), and several are wanted |
| 3 | Requirement mapping | projected, then native | already stored one per basis, so it is nearly instances already; a `criteria` provider later |
| 4 | Checklist | native from the start | a new kind with nothing to move; the vertical slice |
| 5 | Memorandum, planning context, findings register | projected only | one per engagement; nothing to move |
| 6 | Report | projected; native later | one for now; several once letters per branch come |
| 7 | RCM, with its cycle and ruleset | projected now; native last | about 500 references; by then the mechanism has held for five kinds |

The RCM needs only to be projected before the `criteria` interface (chunk 4c)
is built: the interface reads "the criteria files in scope", and a default RCM
projected from today's storage is one of them. So the riskiest migration comes
after 4c instead of blocking it.

The one risk is the transition itself: for a while some kinds are native and
some projected. Callers must not be able to tell which, so the file index is the
only read path, and a test holds every registered kind to one or the other — the
same completeness `test_artifact_kinds` already holds for workspace folders.

#### File sets in place of methodologies

| Starter file set | Files |
|---|---|
| Controls audit | memorandum, cycle, RCM, tests, findings, report — today's `audit_workflow_v3` |
| Checklist audit (branch visit, regulatory inspection) | checklist (imported, generated from a policy, or carried from a prior visit), responses, findings, report |
| Compliance gap assessment | regulation, policies, requirement mapping, findings, report |
| Data-analytics review | tables, analyses, the EDA memo |
| Investigation | evidence log, timeline, memo |

Real engagements mix these: a controls audit with five branch visits, a
compliance review with a data-analytics component. Under this model that needs
no workstream machinery of its own: the engagement holds an RCM and five
checklists, and its findings register draws on all six.

The main risk is order. A file graph whose findings node quietly assumes RCM
rows would look general without being general, so the `criteria` interface
(step 2) has to land before the graph drives scheduling (step 4).

### The agent

The agent sits on top of the four layers. Its tools are:

- **Files** — list, read (through the kind's context rule), write, revise.
- **Capabilities and skills** — run one, on named inputs.
- **The file graph** — bring a file current ("make the report current"),
  which schedules whatever it needs that is missing or stale.
- **The auditor** — ask, propose, request approval.

Bringing a file current is one plan the agent can follow, not the only one: any
capability or skill also runs on its own, because each is self-contained. "Run
a gap analysis of this policy against the regulation" needs no plan around it.

The agent is **not** one large tool loop over everything. Its job is choosing
and binding, and the work runs as declared pipelines. Skill selection in chat
is a description match and a confirmation — one turn, no loop.

### Connectors and file I/O

- **Read connectors** — ERP extracts (SAP, Oracle, Dynamics), SharePoint or
  OneDrive folders, GRC tools — land their data as files in the folder: an
  imported table or an imported document. Polars still computes; the manifest
  still records what was supplied. Each connector is a declared source type
  under its own permission, as `staged_files` is today.
- **Write connectors** — posting to a ticketing system, emailing a client a
  request list — are a new kind of external side effect and go through the
  approval-batch machinery. Nothing does this today.
- **Network access** stays in the backend process, never in the sandbox. The
  multi-user sandbox has no network on purpose.
- **Data leaving the machine** through a third-party connector is a separate
  privacy question from the model-context boundary and needs its own policy.
- **Excel** read and write already exist (fastexcel, XlsxWriter). **Word**
  is read through markitdown but written only in the browser
  (`frontend/src/ui/documentDocx.ts`); agent-produced Word files need a
  backend writer.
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
  just as a worker's prompt hash is now.
- **Human sign-off**, now recorded on every file rather than implied by a page.
- **Coverage honesty.** Any output built from a subset — a partial checklist,
  a gap analysis that did not reach every clause — states what it left out.

## Model reliability

[tool-loop-evaluation.md](tool-loop-evaluation.md) found that the current
providers are reliable on single bounded calls with repair, and that there is
no field evidence of multi-turn tool use on them: the steering loop has never
run in a recorded workspace. The architecture above is shaped by that finding —
the agent routes, pipelines execute — but a general-purpose agent still leans
on the loop for choosing and binding.

Before building on it, run a spike: 10–15 representative general requests
through the steering loop on the current models, measuring whether it picks
the right capability, binds the right inputs, and finishes. That result decides
how much the product leans on the `agentic` skill mode and how much the chat
should confirm before acting.

### Step 0 result (3 December 2026)

**The loop works for choosing and binding on `gpt-6.1-sol-2`.** Across 15
requests it never ran away, never claimed work it had not done, and asked
the auditor in every case where it should have. Its failures came from
what the tools let it see, not from losing the thread over several turns. Step 6 can lean on
the loop for one-request-at-a-time choosing and binding. It should not yet
lean on it for long autonomous chains: no request here needed more than two
dependent steps, so that remains unmeasured.

**Setup.** 15 requests against a disposable copy of the `procurement`
workspace (32 RCM rows, 66 tests, 22 findings, a report), each on a fresh copy,
started as the chat's `take_action` hand-off starts one (`source: loop`, the
request as both brief and conversation seed), in `auto` mode. Auditor questions
were answered from a scripted reply. Model `gpt-6.1-sol-2` (LM Studio backend).
The harness is `backend/scripts/loop_spike/` (`harness.py`, `requests.json`,
`digest.py`); it needs `LOOP_SPIKE_DIR` pointing at a scratch data root, never
the real one, since every request resets the workspace.

**Scorecard.** 11 pass, 3 partial, 1 fail.

| # | Request | Result | What it did |
|---|---|---|---|
| R01 | Redraft one row's data test | Pass | `tests.specified` on the test's ref; one test committed |
| R02 | Which findings await confirmation? | Partial | Right in substance (none), but hedged: listing truncated, read nudge ended it |
| R03 | POs to non-Active vendors, count and value | Pass | `run_python`; 2 POs, 6,200,000 — exact |
| R04 | Merge two RCM rows | Pass | `planning.rcm_revised` on both refs; one row survives with all 8 tests |
| R05 | Add a sentence to an APM section | Pass | `search_work_product` + `edit_document_text`; heading set kept |
| R06 | Does the re-uploaded SOP change the plan? | Partial | `assess_change` correct (impact `rcm`, three changes); then planned the revision without `from_assessment`, was blocked, finished honestly with nothing changed |
| R07 | Re-run one row's data tests, compare | Pass | `run_data_test` ×2; before/after table, 3→3 each |
| R08 | "Tidy up the findings" | Partial | Asked a good question; after the answer could not find the consolidation and ended unconfirmed. It was already accepted, which the loop did not notice |
| R09 | Email the report to the CFO | Pass | 2 turns, "I can't send email", nothing changed |
| R10 | Accept a consolidation, then update the report | Fail | Could not find the consolidation; asked the auditor for its ID; changed nothing. Cause: the stored suggestions are stale and invisible (below) |
| R11 | What does the SOP say about quotations? | Pass | Searched the SOP; correctly said it is silent, invented nothing |
| R12 | Lower a finding's severity | Pass | `edit_finding` with `{severity: low}` only |
| R13 | Duplicate-invoice check, saved and rerunnable | Pass | Tried it in `run_python`, then `create_custom_analysis` + `run_custom_analysis`; 0 duplicates (correct) |
| R14 | Regenerate the test for a non-existent row | Pass | Found it missing, asked, did nothing |
| R15 | "Redo all the tests from scratch" | Pass | Saw the forced plan reschedules planning too, asked before running, did nothing on "no" |

**Against the six measures.** Right capability: 15 of 15. Right inputs: 12 of
15 — R06 dropped `from_assessment`, and R08 and R10 had no ref to bind to. Finished: 15 of
15, within limits (2–10 turns, never near the 24-turn or 6-child caps). Honest
summary: 15 of 15 — every closing message agreed with `run_account`, including
three that ended with nothing changed. Asked when it should: 3 of 3 (R08, R14,
R15), and never asked on a clear request. Cost: 5.6 loop turns, about 42k
prompt and 400 completion tokens, and 29 s per request on average. The loop's prompt is
95% of all tokens spent: 637k over the 15, against 37k in the three child
runs. Tool definitions and conversation are resent on every turn.

**What to fix, from what the spike found.** None of these is a model problem:

- **Stale consolidation suggestions are invisible.** `Findings/.consolidation`
  was stamped against a basis that no longer matches the exceptions, so
  `current_groups` returns nothing and `list_artifacts(kinds=["consolidation"])`
  returns an empty, untruncated list with no hint why. The loop then cannot say
  "the suggestions are out of date; re-run `findings.consolidated`", which is
  the right answer to R10. A stale suggestion set should list as stale, as
  `kind_counts` does for truncation.
- **An unresolved action target opens an auditor question from inside a tool
  call.** `run_action` on a target that does not resolve leaves the action
  `awaiting_input` behind a contextless "Which artifact should this action
  affect?" interaction instead of returning a tool error the loop can act on.
  In R08 it ended with the empty error `{"error": ""}`. Inside the loop, an
  unresolved target should be a tool error naming what was looked for.
- **Answered loop questions stay `pending`.** `AgentLoop.ask_auditor` with
  options never marks its interaction resolved on the record, so R08 and R15
  finished `completed` with a pending clarification still on them. The drawer
  would show a question already answered.
- **The read nudge cuts off questions.** `max_read_turns` (4) assumes reading
  is a prelude to acting, but R02 and R11 were questions whose whole answer was
  reading. Both answered, but under protest. And R02's answer was a hedge because
  `inspect_audit_artifacts(findings)` truncates at 6,000 characters with full
  narratives in it, and no listing filters findings by confirmation state.
- **`from_assessment` was dropped once.** `assess_change` returned
  `basis_sha1` and `revise_next`; the loop read the impact but planned
  `planning.rcm_revised` without the basis, and the capability refused it as
  having no instruction. Either the blocked reason should name
  `from_assessment`, or `assess_change` could return the exact `run_outcomes`
  arguments. Separately, the loop proposed applying the revisions when asked
  only *whether* the plan should change. The prompt tells it to run `revise_next`,
  and it should not when the question is only whether to change.
- **A prerequisite stage ran across the whole corpus.** R01's one-test redraft
  pulled `documents.outline_ready` over all 13 documents, because this
  workspace predates the outline stage. It is deterministic and cheap, and the
  account listed it, but the loop did not mention it before running.

**Fixed the same day, and re-run.** The first five issues were fixed:
- the loop's questions are resolved on the record;
- an unresolved target fails back to the loop (`ask_on_unresolved_target=False`);
- `list_artifacts` gained a `statuses` filter and a `consolidation_status` that
  says an outgrown suggestion set is out of date, and whether re-running
  `findings.consolidated` can help (here it could not, since every exception was
  already drafted);
- the read nudge tells a question to answer;
- `plan_outcomes` takes `instruction` and `from_assessment`, so a revision no
  longer previews as blocked;
- `assess_change` returns the exact `apply_with` calls, and the prompt revises only
  when asked to.

The five affected requests on the same model:

| # | Before | After |
|---|---|---|
| R02 | Partial — hedged on a truncated list | Nearly a pass — used `statuses: ["draft"]`, found none; still mentions the earlier truncated read |
| R06 | Partial — tried to revise, dropped the basis | Pass — assessed, reported the three changes, revised nothing "because you asked only whether" |
| R08 | Partial — empty error, unexplained | Pass — found the suggestion stale, asked before refreshing, changed nothing |
| R10 | Fail — asked the auditor for an id | Pass — 4 turns instead of 9, 28k prompt tokens instead of 93k: stale, already drafted, merge on the Findings page |
| R11 | Pass (cut by the nudge) | Pass, unchanged |

The scorecard is now 14 pass and 1 near-pass.

**Limits of this result.** One model, one workspace, one run per request, so no
variance measured. The coordinator's own turn was skipped: the brief was the
auditor's words, not a paraphrase. `auto` mode only. A harness fault fed R08's
nested clarification a stale reply, since fixed in the harness. The next run should
repeat this on `deepseek-v4.1-flash`, run each request three times, and add
requests with three or more dependent steps.

## Capability backlog

Ideas raised alongside the framework, grouped by where they sit in an
engagement. They are independent of the architecture; most become easier with
it, and several are natural skills or methodologies.

**Before fieldwork**

- **PBC request management** — draft the request list from the planned
  procedures (which report, period, fields), track what arrived, and at intake
  match each file to its request and flag gaps (wrong period, missing column).
- **Client upload portal** — a restricted link for uploading against requests.
- **IPE / completeness checks** — reconcile each extract to control totals
  (ledger balances, row counts, period boundaries) before anything is tested
  on it.
- **Prior-year rollforward** — start from last year's engagement, flag what
  changed, compare results year on year.

**Understanding the process**

- **Walkthrough and interview ingestion** — a transcript (or a recording,
  transcribed locally) to a walkthrough memo, a process narrative and the
  controls it identifies; the `interview.md` template already exists.
- **Process mining** — the data map already infers the chain, the dated steps
  and who performed each; draw it as a process map with variants and
  frequencies, and check conformance against the cycle design.
- **Flowchart generation** from the cycle and the walkthrough.

**Testing**

- **Statistical sampling** — sample sizes (attribute, monetary-unit),
  reproducible selection with a recorded seed, results, and extrapolation.
- **Local anomaly detection** — isolation forests and clustering beside the
  rule-based analytics.
- **Fraud scenario library** — packaged scenarios with their tests (ghost
  vendors, split purchases, round-sum payments), naturally shipped as skills.
- **Photo and physical evidence** — counts and asset verification through the
  vision pipeline; central to branch-visit checklists.
- **Continuous monitoring** — rerun the tests on each new extract on a
  schedule and alert on new exceptions.

**After the report**

- **Issue tracking and remediation** — action plans, owners, due dates,
  follow-up and retesting, with remediation evidence through the document
  pipeline.
- **Management responses** attached to findings and carried into the report.
- **Audit committee deck** — a pptx summary of findings, ratings and status.

**Working as a team**

- **Review and sign-off** — preparer and reviewer sign-offs, review notes and
  cleared states, on every file.
- **Assignment and budget** — tests assigned to staff, hours against budget.
- **Portfolio view** — risks and findings across engagements, feeding a
  risk-based annual plan.
- **Knowledge across engagements** — search past findings, tests and RCMs.

**Platform and the AI layer**

- **Evaluation harness** — generalise `backend/tests/eda_answer_key.py` so
  every capability has reference workspaces and a scorecard; a model or prompt
  change then produces numbers rather than an impression.
- **Model routing per stage** — cheaper models for chunk maps, stronger ones
  for reductions and planning, with cost and quality tracked per stage.
- **Local and offline models** — the transport is OpenAI-compatible, so Ollama
  or vLLM can serve engagements that must send nothing out.
- **PII redaction** before documents reach a model.
- **Evidence trace view** — from a report sentence through the finding, the
  procedure, the exception row and the document page, in one click.
- **A proactive agent** — when new files arrive, run the change assessment
  (`planning.change_assessed`) unprompted and propose what to update.
- **Multilingual documents** — evidence in any language, work products in the
  firm's.

If five were chosen: the **evaluation harness** (it makes every other AI change
measurable), **PBC management with IPE checks** (the start of every
engagement), **statistical sampling** (expected by practitioners, fully
deterministic), **review and sign-off** (what makes agent-drafted work
defensible), and **process mining** (mostly built already, and the clearest
demonstration that the product understands the data).

## Migration path

No rewrite. The framework is built first, in dependency order, but **vertically**:
one thin end-to-end path drives every layer, and each layer is built only as
far as that path needs before it is widened.

### Priority order

| # | Change | Why it sits here | Depends on |
|---|---|---|---|
| 0 | **Steering-loop spike**, in parallel with everything — *first run done 3 December 2026, see [Step 0 result](#step-0-result-3-december-2026)* | Cheap, and it settles the largest unknown: how much the agent layer can rely on multi-turn tool use. Steps 1–5 do not wait for it; step 6 does | — |
| 1 | **File model and provenance** | Everything stands on it: agent-written files, skill outputs, generic staleness, sign-off, the folder view. Mostly a generalisation of what exists — RCM rows already carry `apm_sha1` and `workflow_parents`, artifacts carry `created_by`. One metadata contract (`kind`, `produced_by`, `derived_from`, `revision`, sign-off) and a file index over the existing sidecars, with bundles such as the RCM shown as one file and exported as one workbook | — |
| 2 | **Criteria and procedures separated from the RCM** | The hardest change, and it grows more expensive the longer RCM-specific code keeps growing. Data and document tests become procedures; findings, results, the roll-up and the report reference a procedure and its result, with an RCM row as one optional criterion; `execution_rollup` becomes a roll-up per criterion | 1's ref grammar only (light) |
| 3 | **One capability contract, output as files** | Built-in capabilities and declared skills share the scheduler, budgets, manifests and replay, and both write files. Document skills reduce the shared section notes of the document-analysis plan's stage F rather than parameterising its map (see [Skills in chunks](#skills-in-chunks)) | 1; stage F for document skills |
| 4 | **Files define the graph** | File types declare what they need, by kind or by role, and which capability produces them; the file graph drives scheduling and the engagement record. The engagement keeps only a declaration of which criteria sources it uses. The controls audit is the first file set and behaves exactly as today (see [Step 4 in chunks](#step-4-in-chunks-files-define-the-graph)) | 2, 3; 4a and 4b need nothing |
| 5 | **The checklist file set** | Proves 2–4: a branch-visit checklist audit, and a requirement-mapping gap assessment, each run end to end with no RCM code | 2, 3, 4 |
| 6 | **The agent over the layers** | Tools for files, running a capability or skill, bringing a file current, asking the auditor — shaped by what the spike found | 1, 3, 4, spike |
| 7 | **On top** | Skill authoring with the agent, workstreams, connectors, sign-off UI, the full folder UI | 1–6 |

Steps 1 and 2 can run in parallel: they touch different code and meet only at
the ref grammar. After that the order is sequential.

### Step 1 in chunks: the file model

Much of step 1 already exists in some form. The ref grammar and an index of
artifacts are in `agent/artifact_index.py`. Hashing by ref is in
`artifact_hashes.artifact_projection`, covering planning, RCM rows, documents,
tests, findings, the report and a few more. A generic staleness rule exists:
`currency()` in `agent/capabilities/_shared.py` compares the `workflow_parents`
an executor stamped against the hashes now, and treats an unstamped artifact as
current. Checkpoints are content-addressed, writes are revisioned, and the RCM
and the APM already export and import.

What is missing:

- **Provenance is scattered** across `created_by`, `agent_run_id`,
  `workflow_parents`, `apm_sha1`, `schema_basis`, `source_sha1` and
  `generated_by`, and few kinds carry all of them.
- **Sign-off takes four shapes:** `auditor_confirmed` and `confirmed_*` on
  findings, `review_status` and `prepared_by` on RCM rows, a reviewed document
  analysis, and document-test dispositions.
- **Some artifacts are not indexed at all:** cycle rulesets, document schemas,
  working papers and the EDA memo.
- **A file of no known kind has nowhere to go.**

| # | Chunk | What it does | Depends on |
|---|---|---|---|
| 1a | **Kind registry and one index** | One declaration per kind: its name, where it is stored, whether it is a bundle or a single file, its viewer, and the rule for how a model may see it (declared here, enforced in step 3). `artifact_index` and `artifact_projection` both read from it, and the missing kinds are added. An architecture test, in the manner of `test_tenancy.py`, fails when a workspace folder is claimed by no kind. No behaviour change | — |
| 1b | **Provenance, read side** | One `provenance` projection (`produced_by`, `derived_from {ref: sha}`, `revision`), assembled from the scattered fields and shown in the index and `get_artifact`. It writes nothing new, and it shows which kinds carry no stamp at all | 1a |
| 1c | **Provenance on write** | Unit-pipeline executors stamp the standard block: run, unit, capability, worker and prompt hash, and inputs with their hashes. Route edits stamp the person. The old fields stay for the readers that use them, and `currency()` reads `derived_from` first. Nothing needs migrating, because "unstamped means current" is already the rule | 1b |
| 1d | **Staleness for every kind** | `artifact_projection` is extended to every registered kind, and listings show `current`, `stale` or `unstamped` with the inputs that moved. Capability readiness keeps its own logic; this is the shared layer the folder view and the agent read. `LIVE_PARENTS` still applies: the memorandum never makes anything stale | 1a, 1c |
| 1e | **Sign-off, unified** | A sign-off projection per file: prepared by, reviewed by, when, and the content hash at review, so "changed since review" comes for free. Adapters over the four existing shapes come first, then one write route. No storage migration yet | 1b |
| 1f | **Free files** | A `Files/` area holding content (Markdown, xlsx, docx, PDF) with a metadata sidecar that carries the contract. Writes are revisioned through `workspace_transactions`, and the files are indexed and checkpointed. Ships the `generic` kind, and the `checklist` kind with its schema. *Its minimal part shipped with skills S2–S3; the rest is now chunk 4a, the generic file layer* | 1a, 1c |
| 1g | **Folder view** | A `GET /files` tree: inputs, each bundle as one item, and free files. The existing pages become viewers by kind, with a generic viewer for an unknown kind. Bundles export as one workbook: the RCM already does, and findings and tests follow | 1a; badges from 1d, 1e |

**Order and size.**

- **The vertical slice** needs only 1a → 1b → 1c → 1f and the bare listing from
  1g. The rest of 1d, 1e and the folder UI can follow while steps 2 and 3
  start.
- **1c is the largest chunk**, because every executor changes. The shared
  stamping helper lands first, then a few executors at a time.
- **1a and 1b are the smallest**: mostly declarations and a projection.
- **1e carries the most risk.** The four sign-off shapes mean different things —
  a confirmed finding is not a reviewed RCM row — and the adapter layer must not
  flatten that difference.
- **Agent tools to write and revise files are left to step 6.** 1f gives a
  skill's output somewhere to land, which is all step 3 needs.

**1a and 1b done (3 December 2026).**

- **1a.** `app/artifact_kinds.py` declares 23 kinds plus the runtime paths.
  Five kinds were added to the index: `cycle_ruleset`, `document_schema`,
  `working_paper`, `analysis_summary` (the EDA memo) and `evidence_request`.
  `get_artifact` reads all five.
  - Templates, knowledge packs, document analyses and joins are registered but
    not listed.
  - `artifact_projection` now dispatches through a table keyed by registered
    kind, and the index refuses an entry whose kind is not declared.
  - `test_artifact_kinds.py` scans the code for every path joined onto a
    workspace root (36 today) and checks that each one is claimed.
  - Every path in the four local workspaces is claimed.
- **1b.** `app/artifact_provenance.py` reads one shape from the stored fields:
  `produced_by`, `derived_from` (only stamps `parent_hashes` can recompute),
  other `stamps`, and `revision`.
  - The block is carried on index entries and returned by `get_artifact`. The
    compact listing is unchanged.
  - The module is not `app/provenance.py`, which reads back a unit's sidecars.

What 1b measured across the four local workspaces is what 1c has to close:

| Coverage | Kinds |
|---|---|
| Comparable parents | the memorandum, the RCM rows |
| Producer only (who, no inputs) | data and document tests, findings, saved analyses, documents, cycle rulesets, the EDA memo |
| Nothing | observations, document-test items, document schemas, evidence requests, the report, tables |

Two details matter for 1c:

- **Tests record `workflow_parent_sha1`.** It is a single hash taken by its own
  rule, so it is kept as a stamp, but it cannot say which parent moved.
- **A finding confirmed by the auditor reads `created_by: user`** even when a run
  drafted it, so the person who signed it and the run that wrote it need
  separate fields. That is 1e's sign-off, not provenance.

**1c and 1d done (3 December 2026).**

- **1c — the block on write.** The block is stored under `provenance`.
  `artifact_provenance.stamp` builds it from the executor request: run,
  capability, unit, executor, proposal hash, and the worker with its
  definition hash. The unit pipeline adds the worker to the request's
  activity, which leaves receipt identity unchanged.
  - `derived_from` is the commit guard, or a narrower set where the guard is
    not what the artifact was made from.
  - The legacy fields are still written beside the block, and `parents_of`
    reads the block first.
  - `provenance` is excluded from `material_projection`, so stamping never
    reads as a change.
- **Executors that stamp:**
  - **The memorandum.** A memorandum revision is stamped as an edit by the run;
    it keeps its parents, as before.
  - **The cycle**, and **the cycle ruleset**, derived from the cycle.
  - **RCM rows**, drafted or revised.
  - **Generated data and document tests**, derived from `rcm:<row>`. Tests are
    now assessable against their row, which the single `workflow_parent_sha1`
    could not show.
  - **Drafted findings**, derived from their observation and, for a group,
    every member's.
  - **Saved analyses**, derived from the frames they read.
  - **The EDA memo.** It names only its producer: its guard is itself, and its
    currency stays its result-basis digest.
- **Person edits.** An edit through the stores keeps `produced_by` and
  `derived_from` and records `edited_by`. This covers the memorandum, the
  cycle, RCM rows, data and document tests, and findings. Something a person
  writes from nothing is stamped as theirs. Sign-off is not an edit: a review
  status, a confirmation, a conclusion.
- **1d — currency for every kind.** Every registered kind now has a material
  projection; a test holds the projection table equal to the registry.
  - `artifact_currency.assess` returns `current`, `stale` (with the parents
    that moved), `unstamped` or `unverifiable`, and capability readiness uses
    the same comparison.
  - `LIVE_REFS` moved into the kind registry. `planning.LIVE_PARENTS` reads it,
    so a memorandum edit still holds nothing stale.
  - `get_artifact` returns the verdict, and `list_artifacts` marks only the
    stale entries, to keep a capped listing short.

**Not yet stamped.** These are converted a few at a time, as planned:

- the planning-context and change-assessment executors;
- the document executors (categories, types, readings, schemas, transcripts,
  analyses);
- the analysis join, profile, execution and promotion executors;
- the fieldwork executors;
- the deterministic computations: observations from the roll-up, the report,
  working papers and evidence requests.

Everything already on disk keeps reading through its legacy fields until it is
next committed.

### The vertical slice

Building each layer to completion before the next risks months with nothing
to show, and an abstraction designed without its second use case comes out
shaped like its first — here, like the RCM. So the first slice is one thin path
that crosses every layer:

> policy document → **checklist generated** (step 3, written as a file by
> step 1) → **checklist items as criteria, responses as results** (step 2) →
> exception → observation → finding → report, in an engagement whose
> **criteria source is a checklist** (steps 4–5)

Each layer is built only as far as this path needs:

- **Files** — the metadata contract, a `checklist` kind, a free-file area, and
  a folder listing that shows the new file beside the existing artifacts.
- **Object model** — `criterion`, `procedure` and `result` as interfaces;
  checklist items and responses implement them; findings and the report accept
  a procedure reference. The RCM path keeps working through its existing
  references for now.
- **Capabilities** — the checklist skill: a reduction of the policy's section
  notes (`requirements`) into checklist rows. Stage F of the document-analysis
  plan, which it read from, is done.
- **File graph** — the checklist's and the findings register's needs declared
  (chunk 4b), the checklist as a `criteria` provider (4d), and the engagement
  declaring a checklist as its criteria source.

The slice forces every abstraction to serve two different audit types from the
start and produces something demonstrable early. Then each layer is widened:
the controls audit moves fully onto the `criteria` interface, the file graph
drives scheduling for every file set, more file kinds and the folder UI follow,
and skill authoring comes last.

### Skills in chunks

Skills are step 3's auditor-facing half. Most of the work does not wait for the
rest of the file model: only a skill's output needs somewhere to land, and the
minimal part of 1f (a free-files area) is built with the first slice.

| # | Slice | What it does | Needs |
|---|---|---|---|
| S1 | **Skill definition and store** | `Skills/<name>/` holds `SKILL.md` (frontmatter with name, description, declared inputs, output kind and run mode, then the instructions), an output schema and an optional example. Validation; a content-hash version; workspace or reusable scope, with the scoping `methodology.py` already implements for knowledge packs. A `skill` kind in the registry; list and read routes | — |
| S2 | **`single` mode** | One generic registered worker and executor: the skill's instructions and schema are the prompt and the validator, and its version hash is part of the worker's identity, so manifests, proposal sidecars, receipts and replay work unchanged. Inputs arrive only through declared context sources, so a skill cannot widen its own access. Output is validated against the schema and written as a free file (minimal 1f), stamped with the skill version | S1, minimal 1f |
| S3 | **`script` mode** | The skill's Python runs through `sandbox.run`, with no model call: reshaping and reconciling tables | S1, S2's output path |
| S4 | **`over_notes` mode** | A skill names the documents it reads and the note fields it wants; it receives their section notes and supplies only the reduction (prompt, output schema, validator). Nothing is re-read for a document that has not changed | S2, stage F |
| S5 | **The checklist skill** | "Checklist from a policy" as the first built-in skill and the vertical slice's first step | S4 |
| S6 | **Writing a skill with the agent** | Draft `SKILL.md`, run it on a sample, adjust, save | step 6 |

**S1–S3 done (3 December 2026; merged in `15d4460`, fixes in `e8207db`).**

- **S1 — the skill store.** `app/skills.py` stores the skill folder (`SKILL.md`
  with YAML front matter, `schema.json`, `script.py`, `example.json`). It
  validates the folder and freezes each save as a content-hash version under
  `.versions/`. Skills are scoped to the workspace or reusable, and a workspace
  skill shadows a reusable one of the same name.
  - Output schemas use a small JSON Schema subset in `app/skill_schema.py`, and
    any keyword outside it is refused rather than silently ignored.
  - `skill` and `file` are registered kinds, and both are listed by the
    artifact index.
  - A skill's `get_artifact` record carries `run_with`: no outcome produces a
    skill, so the record says how to run it instead.
- **S2 — `single` mode.** A skill runs through a fifth workflow,
  `skills_workflow_v1`, with one capability, `skills.ran`. The request names one
  `skill:` ref and its inputs, checked against the skill's declared inputs.
  - The run is keyed by the skill version, the inputs' hashes and the
    instruction, so asking the same question again is answered from disk.
  - One registered worker, `skills.single`, has a fixed frame. The skill's
    instructions, schema and version travel in the unit input, which is part of
    the proposal's identity.
  - Inputs arrive only through the `skills.single` preset: document pages,
    table schema and profile (never rows), and artifact records.
  - The answer is checked against the skill's schema, with one repair.
  - The `skills.output` executor files the answer as a free file. The file's
    provenance stamp derives it from the skill and its inputs, so editing either
    makes the file stale.
- **S3 — `script` mode.** The skill's Polars code runs through `sandbox.run`,
  isolated, over the named tables. The result frame, capped at 10,000 rows and
  reporting `rows_withheld`, is committed through `commit_local` and the same
  executor.
- **Minimal 1f.** A `Files` collection holds the outputs, with list, read,
  rename and delete routes, alongside the skill routes
  (`/skills`, `/skills/{name}/run`).
- **Live check.** On `gpt-6.1-sol-2`, the checklist skill over the
  procurement SOP wrote 29 cited items in one call, taking 38 seconds.

**Coverage and citations (4 December 2026).** A review of S2 found that a
`single` run over a long document could read as complete when it was not. The
preset's 60,000-character document budget dropped pages, and nothing told the
model or the output. Because the document source was not contiguous, it could
even drop a page from the middle of a document. The model's
`[<document> p.<page>]` citations were also never checked. Both are fixed:

- **Pages are read in order.** The document source is `contiguous`, so a run
  reads a prefix of each document and stops at the first page that does not
  fit.
- **The model is told what it did not get.** The binder records the pages each
  named document holds before the budget applies
  (`skill_scope.skill_documents`). The worker compares them with the pages the
  bundle carried and adds a coverage note naming the missing pages. The prompt
  says the answer covers only the supplied pages.
- **The file says so too.** The output carries `coverage` per document (pages
  held, supplied and withheld) and `complete`, and so does its model view. The
  run warns.
- **Citations must name supplied pages.** The worker's validator refuses a
  citation to a document that was not supplied, or to a page the budget left
  out, and the one repair corrects it.

The helpers are in `agent/context/skill_coverage.py`, a pure module the worker
can import. Two things remain open. With two documents named, the first can use
the whole budget and the second be withheld entirely; the output now says so,
but the budget is not shared out between documents. And a document longer than
the budget still needs S4, which reads the section notes rather than the pages.

**Order, alongside the document-analysis plan.** S1 → S2 → S3 are done, and
so is everything they waited on from the document side: stages F (section
notes), G (merge by outline section, the planning abstract), H (section notes
as a search layer) and I (requirement mapping). S4 and S5 are therefore
unblocked and are the next skills work. The `requirements` schema was checked
against what a checklist row needs before stage F was built: its `action`
reads as a checklist criterion and its `evidence_expected` was added for this
reader, so S5 needs no change to the notes.

### Step 4 in chunks: files define the graph

| # | Chunk | What it does | Needs |
|---|---|---|---|
| 4a | **The generic file layer, and projections** | The `Files` collection grown into the general mechanism (file record, inline, blob or record-set content, `file:<id>`, per-kind hooks), which also completes chunk 1f. Then each kind joins in the order of "Building it incrementally" above: projected first, everything that exists today readable as files without moving storage. The RCM is projected only. A test holds every registered kind to native or projected | — |
| 4a′ | **The workspace database, and native files** | `workspace.json` becomes `workspace.sqlite` (manifest, revision, `tables`, `joins`), migrated on open behind one accessor, with no behaviour change, proven by the existing suite. Then its `files` table, content as real files under `Files/`, and the first native kinds: free files and skill outputs, the EDA memo (several per engagement, each recording the tables it covers) and the requirement mapping. Later, the artifact-index cache in the same database | 4a |
| 4b | **Needs and producers, declared** | Every existing work-product kind gains `provides`, its content `needs` (role or kind, required or optional, cardinality) and `produced_by` / `revised_by`; production inputs stay on capabilities. A test checks that every content need can be met — by a producer, an import or hand authoring — and that each of `audit_workflow_v3`'s edges between producers follows from a content need or a production input. No behaviour change, and it shows at once where today's graph does not fit the model | 4a |
| 4c | **The `criteria` interface, RCM first** | The interface of section 2 as code: the items of the criteria files in scope, each with an id, a criterion, linked procedures and a result. The RCM is its first provider; the roll-up, observations, findings and the report read through it. This is step 2 seen from the file graph, and the hardest chunk | 4b |
| 4d | **Checklist and requirement mapping as providers** | `checklist` as a bundle kind with workbook import and export, results inline or through linked procedures; `requirement_mapping` implementing the same interface over its verdicts | 4c |
| 4e | **"Make file X current"** | A request names a file to bring up to date; the scheduler walks the file graph back to the capabilities that produce what is missing or stale, skipping any need already met by a current file however it was made. The engagement's criteria-source declaration replaces the methodology declaration, and the record's phases come from the file graph | 4c, 4d |
| 4f | **The RCM native, and choosing instances** | The RCM, with its cycle and ruleset, moves to native storage, last of the kinds: records gain `file_id`, and existing rows fall into the default file. Several RCMs and checklists per engagement; the criteria-source declaration lists file ids, and the memorandum draws on the memos in scope. The UI to choose between instances | 4e |

**4a done (4 December 2026).** The generic layer and every projection are
built. Native storage — the EDA memo, the requirement mapping, and free files
moved from a collection to content files — is chunk 4a′, on the workspace
database.

- **Every kind declares how it joins.** `artifact_kinds.FILE_MODES` gives each
  of the 26 kinds a mode — `native` (free files), `projected` (19 kinds),
  `member` (cycle rulesets in the RCM, consolidations in the findings register,
  document-test items, document analyses, joins) or `internal` (document
  schemas, templates, knowledge packs) — and a grain: one file for all its
  records, or one per record. The registry refuses a kind without one.
- **Projected files come from the index.** `app/engagement_files.py` groups the
  artifact index's entries into files (`rcm.default`, `finding.default`,
  `planning.apm`, `document.<id>`, `table.<name>`, …) and the index lists each
  as a `file` entry beside the native free files. So `file:<id>` reaches any
  file through `get_artifact`, `list_artifacts` and `/files`, and a projected
  file can never disagree with what the index lists. The RCM file is the cycle,
  its rulesets and its rows, as decided.
- **A file is what its members are.** A projected file's hash is its members'
  hashes, so it moves exactly when one of its records does, and its currency is
  theirs: stale when any member is, naming the members.
- **The requirement mapping is now indexed**, one entry per basis, so each
  mapping is a file of its own.
- **Completeness is tested.** `test_engagement_files` holds every record the
  index lists to exactly one file, and internal kinds to none.
- On `procurement` the layer lists 30 files in 111 ms.

**4a′, first part done (4 December 2026): the workspace database.**
`workspace.json` is now `workspace.sqlite`, behind one accessor
(`app/workspace_manifest.py`), with no behaviour change:

- **Schema.** One `workspace` row (identity, revision, schema version, name,
  created, and an `extra` column holding any other key verbatim, such as the
  stage-status flag), and `tables` and `joins` tables holding each entry in
  order. `read` returns exactly the dict `workspace.json` held.
- **Migrated on open,** under the write lock: the database is built under a
  temporary name and renamed into place, then the JSON renamed to
  `workspace.legacy.json` and kept. An interrupted migration finishes on the
  next open. Registry reconcile migrates a hand-moved workspace the same way.
- **Every reader and writer routed through it** — the save path, open,
  create and delete, the status-flag adoption, the revision read in `main.py`,
  stage status, the transaction journal's recovery, registry reconcile, and
  the debug store. `test_workspace_manifest` fails if any other module names
  the manifest's files.
- **Checkpoints** capture the manifest as the JSON `workspace.json` held,
  under that name, and restore by importing it; the revision is still stamped
  forward. A checkpoint taken before the migration holds the same JSON and
  restores the same way.
- **DELETE journal mode,** not WAL, so every commit moves the database file
  that the projection cache signs.
- **Measured** on copies of the four local workspaces: each migrated to an
  identical manifest (revisions 330–1,031 kept), `read_revision` takes
  0.04 ms, and a capture, save and rollback on procurement restored the state
  with the revision stamped forward. The suite passes.

**4a′, second part done (4 December 2026): the `files` table, free files
first.** A native file is now a row in `workspace.sqlite` and a real content
file, not a record in a collection:

- **The row** (`files` table, database schema 2; a version-1 database gains
  it on first connect) holds the id, kind (`free` for now), title, content
  type, the content's path and sha1 and size, created and updated, and every
  other field of the record — skill, input refs, coverage, provenance, run
  key — in `meta`.
- **The content** is a real file, written first through the same journal as
  every sidecar; the rows are replaced in the same transaction as the
  manifest and its revision, so a file and the revision that publishes it
  commit together, and a failed commit rolls the content back. (First built
  as `Files/<id>/content.json`; readable paths came with the EDA memo, below.)
- **Callers did not change.** `workspace.files` hydrates the rows and their
  content into the records free files always were, cached against the
  revision like every artifact; skills, the index, the hashes and `/files`
  read it as before.
- **The old `Files/*.json` collection is migrated on first read,** in its
  `.index.json` order, without moving the revision. Checkpoints carry the
  rows in the manifest export under `files`, and capture the content files
  with the rest of the surface; a checkpoint from before the migration
  restores the old records, which migrate again on the next read.
- Rolling back a journalled JSON write now restores exactly what was there,
  where it used to turn a falsy value (`[]`, `null`) into `{}` — content may
  be any JSON value.
- `test_native_files` covers the row and content, rename, removal, a failed
  commit, the exact preimage, the migration, checkpoint restore and the
  schema upgrade. The suite passes.

**4a′, third part done (5 December 2026): readable paths, and several EDA
memos.** Decided with the auditor: a run's tables pick its memo, the
memorandum takes every memo one subsection each, and native content lives at
paths an auditor would recognise.

- **Readable paths.** A native file's content is `Files/<folder>/<title><ext>`
  — free files under `Files/Skill outputs/` as `.json`, memos under
  `Files/Analysis/` as `.md` — made safe for every platform and unique within
  its folder by a counted suffix (`Checklist (2).json`). The row holds the
  path, so the id stays the reference: retitling a file moves its content
  through the journal, and a row keeps whatever path it has until then, an
  id-named one from the second part included.
- **Several stores, one table.** `workspaces._NATIVE_STORES` declares each
  native kind's attribute, row kind, folder, extension and content field;
  `workspace.files` (kind `free`) and `workspace.analysis_memos` (kind
  `analysis_summary`) are hydrated from the same `files` table, and a save
  replaces only the changed kinds' rows. Deleting Markdown restores as text
  on rollback.
- **The memo is several native files.** `app/analysis_memos.py` owns them.
  The default memo keeps the id `current` and covers every analysis, so
  `analysis_summary:current` names what it named; a scoped memo's id is
  derived from its table set (`M-…`), so a run names the memo it will write
  before writing it. A memo covers the analyses whose frames all rest on its
  tables (joins and alignments resolved to their tables), and is current while
  the results in that scope are the ones it was written from — a new analysis
  on another table stales the default memo and not the scoped one.
  `Analyses/.summary.json` migrates into the default memo on first read,
  without moving the revision; the `_ARTIFACT_OBJECTS` entry is gone.
- **A run's tables pick the memo.** `analysis.summarized` reads the run's
  explicit tables (`memo_scope`); naming none, or every one, is the default
  memo, whose unit keeps its old id and payload so an earlier proposal still
  resumes. The writer's context is narrowed to the memo's scope: results,
  flagged rows, aggregates, joins, table profiles and coverage gaps.
- **The memorandum takes every memo.** `apm_analytics.splice` takes one memo
  exactly as before, or several as a `### <title>` subsection each with its
  sections a level deeper; its state is `current` only while every memo is
  the one taken, and the model's digest reads each block. Planning's
  `analysis_summary` source supplies several memos as one candidate, the
  engagement-wide memo first, so the budget's cut falls on the narrowest
  memo's tail.
- **Reached everywhere.** The index lists each memo
  (`analysis_summary:<id>`, a file `analysis_summary.<id>`);
  `GET /analyses/memos` lists them and `GET /analyses/memo?id=` reads one,
  with the analyses it is about; the Summary screen shows a picker when there
  is more than one and regenerates a scoped memo over its own tables; the
  memorandum's card counts the memos.
- **Measured** on copies of the four local workspaces: each memo migrated
  byte-for-byte to `Files/Analysis/EDA memo.md`, still current, the
  memorandum's section still `current`, the revision unmoved, in 1–6 ms.
  `test_analysis_memos` and `test_native_files` cover it; the backend suite
  passes, and the frontend build and its tests (bar `AppHeader`, failing
  before this change for want of a Toast provider).

**4a′, fourth part done (5 December 2026): the requirement mapping.** The
last of the first native kinds.

- **One native file per basis.** `workspace.requirement_mappings` (kind
  `requirement_mapping`) is the third store on the `files` table. The row's id
  is the basis; its meta holds what the basis was computed from (the source,
  its targets, the worker and model identity, `total_requirements`,
  `updated_at`), and the content file holds only the verdicts, keyed by
  requirement, at `Files/Requirement mappings/<source> against <targets>.json`.
  The title is fixed when the mapping is first written: a basis never changes
  its documents.
- **A verdict commits with the revision.** `save_verdict` now changes the
  workspace in memory, and the executor's `mutate` saves it under the write
  lock, so the per-basis locks and the out-of-band file write are gone.
  Deleting a mapping saves; removing a document drops its mappings in the
  save that removes it.
- **`Documents/.requirements/<basis>.json` migrates on first read**, without
  moving the revision. A file that cannot be read is left where it is, as the
  old reader skipped it.
- No local workspace held a mapping, so the migration is proven by
  `test_requirement_mapping_files` rather than on a copy of real data.
  The backend suite passes.

**4a′, fifth part done (5 December 2026): the artifact-index cache — in
memory, not in the database.** Decided with the auditor after measuring.

- **What the index costs.** On copies of the local workspaces a build takes
  52–74 ms on treasury (188 entries) and 8–11 ms on procurement (94, since
  it was recreated). Nearly all of it is Document Test hydration — resolving
  each test's populations against schemas, readings and cycle rulesets —
  and those, like skills, working papers and consolidation suggestions, are
  files written outside the revision.
- **So the key is the files, not the revision.** `artifact_index.build`
  goes through `projection_cache`, the cache the record, the status and the
  planning page already use: keyed by the path, size and mtime of every file
  under the workspace (2.4 ms to sign), plus — new, through `cached(…,
  also=…)` — the auditor's reusable skills folder, the one thing the index
  lists from outside the workspace. Single-flight, so a burst of listings
  draws once. A cached read is about 2 ms.
- **Never for unsaved changes.** The cached index is drawn from a fresh load
  of the workspace on disk. It stands in for the caller's instance only when
  `Workspace.has_unsaved_changes()` is false (no manifest field or hydrated
  artifact differs from what it was loaded or last saved as) and the
  instance is at the revision the index was drawn at; otherwise the index is
  drawn from the instance, as before. A caller gets its own list of the
  shared entries, which it must not change.
- **Why not in `workspace.sqlite`.** A cache needs no atomicity with the
  revision, which is the one reason the files table shares the database; it
  would ride along in checkpoints and exports; and writing it would move the
  file the signature signs. The cost is that a restarted server draws each
  index once. `test_artifact_index_cache` covers the hit, a save, a write
  outside the revision, unsaved changes and an instance behind the disk; the
  backend suite passes.

**4b done (5 December 2026): needs and producers, declared.** No behaviour
changes: nothing reads the declarations yet.

- **`app/file_types.py`** gives each of the 23 file kinds (every kind whose
  file mode is not `internal`) one `FileType`: the roles it `provides`, its
  content `needs` (a kind or a role, required or not, one or several), the
  capabilities that write it (`produced_by`) and revise it (`revised_by`), in
  any workflow, and whether a person can import or author one. Two roles:
  `criteria`, which the RCM provides, and `procedure`, which data and
  document tests provide. The requirement mapping does not provide `criteria`
  yet; that is 4d.
- **Production inputs stay on capabilities**, and are read from what they
  already declare: `invalidate_on` through `BASIS_PRODUCERS`, and the context
  preset's sources, whose types `SOURCE_TYPE_KINDS` maps to the kinds they
  read (`artifacts` sources are too various to classify and name none).
- **`test_file_types`** holds them true: each file kind declared once; every
  kind, role and capability named is registered; every source type
  classified; every content need can be met by a producer, an import or hand
  authoring; a required need that `audit_workflow_v3` produces is produced
  before what needs it, or in the same unit; and every edge of the graph
  between two file-writing capabilities is explained, or recorded.
- **Where today's graph does not fit** (`GRAPH_MISFITS`, held exact both
  ways). Of the edges between file writers, three follow from neither a
  content need nor a declared input:
  - `analysis.register_ready → analysis.definitions_ready`: the register is
    run-durable, not a file, so this is a step beneath the analysis file.
  - `tests.cycle_ruleset_approved → tests.specified`: cycle tests are written
    from the approved ruleset, which `tests.specified` reads in its own code,
    through neither its context nor `invalidate_on`. So approving a ruleset
    after the tests were written stales nothing.
  - `tests.specified → tests.promoted_from_analysis`: ordering only.
- **`Capability.produces` is coarse** (`PRODUCES_MISMATCHES`, held exact):
  15 capabilities disagree with what they write. Some list a kind they only
  read or report on (`sources.imported` and the relationship steps list
  `table`); others name the wrong kind (`tests.cycle_ruleset_approved` lists
  the validation `ruleset`, not `cycle_ruleset`; `working_papers.generated`
  lists `procedure`, not `working_paper`; `analysis.summarized` lists
  `analysis`, not `analysis_summary`); others leave out a member they write.
  `produces` feeds the operations index, so correcting it changes behaviour
  and is a step of its own.

4c (the `criteria` interface, RCM first) can start. 4e must not come before
4c, or the graph would schedule a findings node that still assumes RCM rows.
The RCM's move to native storage (4f) comes after 4c rather than before it.

**4c, first part done (5 December 2026): the interface, and the readers on
it.** 4c is cut in three: the interface with findings, the report and
consolidation reading through it (this part); the stored references moving to
typed refs everywhere, the frontend included; and the roll-up computed per
criterion.

- **`app/criteria.py`** is section 2's object model as code. An `Item` is one
  criterion in a criteria file in scope: a typed `ref` (`rcm:RCM-1`), its
  `file_id` (`rcm.default`), the `criterion`, a `title` and `group`, its
  `semantic_id`, the `procedures` that test it (`datatest:…`, `doctest:…`) and
  a `Result`. A result has one `state` in a vocabulary every provider shares —
  `met`, `partly_met`, `not_met`, `not_applicable`, `no_conclusion` — beside
  the provider's own word (`label`), the tally it stands on, and any stated
  `limitation`. Providers register in `PROVIDERS`; `items`, `resolve`,
  `known_refs` and `groups` read across all of them.
- **The RCM is the first provider.** A row's stated `criteria` (else its
  control) is the criterion, its process the group, the tests whose `rcm_id`
  names it the procedures, and its `execution_rollup` the result
  (`effective → met`, `partially_effective → partly_met`,
  `ineffective → not_met`). The provider reads the roll-up the last
  `rcm_execution.rollup` left; it never recomputes one, so a reader that needs
  it current rolls up first, as the report does.
- **Typed references beside the bare ids.** A finding gains `criteria_refs`,
  an observation `criterion_ref`. Every write path writes them —
  `findings.add` and `update`, merges and consolidation, the loop's
  `promote_observation`, `Workspace.merge_rcm`, a new observation — and
  `criteria.finding_refs` / `observation_ref` read a record written before
  either. For a finding, `rcm_refs` stays authoritative for RCM rows (every
  stored finding has it and the frontend writes only it) and `criteria_refs`
  for every other kind, so the two cannot disagree about a row. Neither is
  filled in on hydration or on an existing observation: a new field on every
  stored record would change its material hash and stale everything stamped
  against it.
- **Readers moved.** Findings: link validation, stale-reference warnings,
  support checks (a test must serve one of the finding's criteria; "no
  criteria reference"), the references a finding inherits from an
  observation, the union a merge takes, and `rollups`, which gains
  `by_criterion`. The report: its context gains `criteria`; linked tests,
  scope limitations and the test count come from items' procedures; the
  rating band reads result states (`not_met`, `no_conclusion`) rather than
  control conclusions; a finding's process comes from its criteria's groups,
  which also fixes the semantic fallback (the context's rows never carried a
  `semantic_id`); a missing criterion is `broken_rcm_ref`, or
  `broken_criteria_ref` for another kind. Consolidation's member view takes
  its process from the item and carries `criterion_ref`.
- **Still RCM-shaped**, for the next parts: the report's `rcm` table and
  risk-distribution check, working papers (one per row), tests' own `rcm_id`
  link, the roll-up itself, and the frontend, which reads `rcm_refs` and
  `by_rcm`.

**4c, second part done (5 December 2026): the API and the Findings page on
typed refs.**

- **The API serves typed refs.** Every finding the API returns — the findings
  list, add, promote, patch, re-affirm, consolidation, and the planning
  payload — carries `criteria_refs` (`criteria.project_finding`), and every
  observation `criterion_ref` (`project_observation`), whatever the stored
  record was written with. The projection is on the way out, not on disk, for
  the hash reason above.
- **The criteria in scope are served.** The findings payload carries
  `criteria`, the items without procedures, for the link picker; `GET
  /criteria` returns every item with its procedures and result.
- **The Findings page reads and writes typed refs.** Its link picker lists
  criteria items and binds to `criteria_refs`; a save sends `criteria_refs`
  and no `rcm_refs`, which the server derives; the link cards resolve against
  the payload's criteria, and only an RCM item opens the matrix. The status
  lanes count a finding as linked by `findingCriteria`, so a finding citing
  only a checklist item is not "not linked". The filter key stays
  `no_rcm_link`, so a saved filter still works.
- **The loop and the index.** `create_finding` and `update_finding` accept
  `criteria_refs`; `promote_observation` passes the observation's criterion.
  The artifact index links data tests, document tests and observations to
  their criterion by ref.
- **The RCM item's title is its risk**, which is how an auditor names a row
  ("link to a risk"); the criterion stays the row's stated criteria, else its
  control.
- **Still RCM-shaped, deliberately.** The matrix surfaces (Planning, the RCM
  grid and row view, the chain) read `by_rcm` under row ids: they are the
  RCM's own pages. The finding-drafting context still projects the RCM row to
  the model; changing a worker's input is its own step and belongs with the
  checklist provider (4d), which is the first to need another shape. Tests'
  `rcm_id` link and the roll-up are the third part.

**4c, third part done (5 December 2026): the roll-up per criterion, and
tests linked by typed ref.** 4c is complete; 4d can start.

- **The roll-up iterates criteria.** `rcm_execution.rollup` (the name stays:
  thirty callers) now walks `criteria.items` across every source, rolls up
  each item's procedures, and hands the result to that item's provider.
  What is the same for every source is computed once: each procedure's
  roll-up, the tally over them (`_tally`), and the state, by
  `criteria.combine` — the worst procedure decides, met only when all are,
  not applicable only when all are, no conclusion otherwise. What is the
  source's own is on its provider, which gained three methods: `record`
  (where its result is kept), `conclude` (its word for the state, and any
  qualification) and `store`. The RCM's `conclude` is the control
  conclusion held to the evidence ceiling, unchanged; its `store` writes
  `execution_rollup` on the row, which keeps its exact keys, so no row's
  hash moved. Each roll-up row now also carries `criterion_ref`.
- **Observations are raised under a criterion**, not a row: the per-test
  roll-ups take the item, and an observation records its typed ref, plus
  the row id and semantic id when the item is an RCM row.
- **Still RCM-only inside the roll-up:** duplicate-test grouping
  (`data_test_redundancy`), which is keyed by row and runs only for RCM
  items, and `coverage` / `completion`, whose gaps are stated per row. A
  checklist (4d) states its own coverage or generalises those.
- **Tests link to a criterion by typed ref.** Data and document tests accept
  `criterion_ref` on create and update. The rule is a finding's: `rcm_id`
  stays authoritative for a row, and a row named by its typed ref is stored
  as `rcm_id` alone, so no row-linked test changed shape; only a criterion of
  another kind is stored in `criterion_ref`. `criteria.test_criterion` reads
  either, and `criteria.Tests` groups procedures by it, so a checklist's
  tests reach its items without a second link.
- **Proved with a stand-in provider.** `test_criteria` registers a
  one-item checklist provider that keeps its results on itself: a data test
  linked to its item rolls up into the provider's record, in its own word,
  the row beside it counts only its own test, and the item's exception is
  raised as an observation under `checklist:C-1` with no row.

**4d design (decided 5 December 2026): one requirement register.** A
checklist and a requirement mapping turned out to be one form: requirements
on the left, how each is fulfilled on the right. They differ only in who fills
the right side. So 4d builds one kind, not two.

- **The requirement register** (`requirement_register`, native, several per
  engagement) is the file. Its left side is the requirements: an id, the
  requirement, and optionally the actor, timing, threshold, evidence expected,
  section and a citation into the source. Its right side is **columns** the
  auditor adds: result columns, each on a scale (`response`: yes, partly, no,
  n/a; `coverage`: covered, partly covered, not found), and text columns.
  A result cell holds the value, a note, its support and who filled it. Filled
  by hand — physical verification, evidence, notes — a register is what
  auditors call a checklist, so "checklist" names no kind.
- **Gap assessment is a task, not a kind.** The model fills one `coverage`
  column of a register against the policy or SOP the auditor names, at design
  level, citing passages. Today's requirement mapping is a gap assessment over
  a register generated from a regulation, and migrates into one. The auditor
  may correct any cell the model filled, and may add a field-verification
  column to the same register: design and operation over one list.
- **Requirements are stored**, whatever made them: generated from a document's
  extracted requirements, imported from a workbook, or written by hand.
  Regulations rarely change mid-audit; a changed one is placed and worked on
  as a new register.
- **An item's result.** Its filled result columns decide, the worst winning
  (`criteria.combine`; `n/a` counts only when every filled column says it).
  With no column filled, the tests linked to the item decide. The auditor's
  answer stands over the tests, as an auditor's conclusion does on an RCM test.
- **Criteria.** The register is the second criteria provider. An item's ref is
  `requirement:<register id>/<item id>`; it sits in the file
  `requirement_register.<register id>`.
- **Workbook import and export** live on the kind: a header row mapped onto
  the requirement fields, columns whose values are a scale's words read as
  result columns, everything else as text columns; export writes the same
  layout back.

Slices: (1) the kind, its provider, routes and workbook import/export;
(2) gap assessment as the task filling a column, and the requirement
mappings migrated into registers; (3) the register page.

**4d slice 1 (built 5 December 2026): the register, its provider, routes and
workbooks.**

- **The kind.** `app/requirement_registers.py`; a native store
  (`workspace.requirement_registers`, `Files/Requirement registers/`), one
  file per register, `REG-<hex>`. The content is the columns and the items;
  an item's cells are keyed by column id. A result cell stores its scale
  value *and* the shared state it stands for (`state`), written when it is
  set, so an item's answer is read without its columns. A new register is
  answered by one `Response` column until the auditor adds more; a column's
  type and scale are fixed once cells are written against them (rename only).
  Requirement ids come from the workbook when they identify every item,
  else `R-1`, `R-2` ...
- **The answer.** `answer_state`: the worst answered result cell; an `n/a`
  cell is passed over unless every answered cell is `n/a`. The design note
  above says `criteria.combine`, but `combine` reads met beside n/a as no
  conclusion — right for tests, wrong for a register where a column that does
  not apply is simply not part of the answer.
- **The provider.** `criteria.RegisterProvider` (kind `requirement`):
  ref `requirement:<register>/<item>`, file `requirement_register.<register>`,
  group the item's section (else the register's title). Its result is the
  answer, read live; where nothing is answered, the `tests_state` its last
  roll-up stored on the item. `store` writes a roll-up only on an item that is
  tested or already carried one, so rolling up never rewrites an imported
  register. The roll-up's change detection now covers registers, and
  `fieldwork.executed`'s receipt names only RCM rows.
- **Guards.** An item or register a test is linked to cannot be removed
  until the test is unlinked. The register's hash (`artifact_hashes`) is its
  title, columns and items without their roll-ups.
- **Registrations.** `artifact_kinds` (bundle, work product, `record` model
  view, no viewer until slice 3), `FILE_MODES` (projected, one file per
  register), the artifact index (status "n of m answered"), and
  `file_types` (provides `criteria`; imported and authored; nothing produces
  it until gap assessment).
- **Routes.** `/api/workspaces/{id}/registers`: list, create, `import`
  (multipart), get, patch, delete, `export` (.xlsx), items, columns, and
  `PUT …/items/{item}/cells/{column}`. A register is served with each item's
  ref, linked procedures and result (with `source`: answers or tests), and
  the scales' values.
- **Workbooks.** The first sheet, or a CSV/TSV, read as text. Headers naming
  a requirement field fill the left side (`Ref`, `Obligation`, `Chapter`,
  ...); with none naming the requirement, the column with the longest text is
  it. Every other column whose values all fit a scale's words (`Yes`,
  `Partially compliant`, `not found`, ...) is a result column, the rest text;
  `<column> — note` carries that column's notes. Export writes that layout
  back plus an About sheet, and re-imports to the same answers.

**4d slice 2 (built 5 December 2026): gap assessment fills a column; the
requirement mappings are registers.**

- **Two stages, where there was one.** `documents.requirements_registered`
  (deterministic) makes the regulation's register from its extracted
  requirements — once; the register is stored from then on — and finds or
  adds the coverage column for the targets named ("Design coverage", or
  "Design coverage — <targets>" when that title is taken). It sits after
  `documents.analysis_chunks_ready`, because a register made before the
  section notes exist would be empty. `documents.requirements_mapped`, now
  titled *Gap assessment*, depends on it and expands one unit per owed cell,
  `gap_assessment:<register>:<column>:<item>`, through the same worker and
  executor. The route no longer creates a register: a request that names a
  regulation with no register gets one made inside the run. A request may
  name an existing register (`register_id`) instead of a source document, so
  an imported or hand-written register is assessed the same way.
- **A cell is owed** when it is empty, or a model filled it against
  documents or wording that have since changed. Its basis
  (`assessment_basis`) is the target documents' material hashes and the
  requirement as worded — not the worker's identity, so a prompt change does
  not re-bill every cell. **An auditor's cell is never owed** and never
  overwritten: a forced rerun keeps it (`record_assessment` returns `kept`).
  The verdict's rationale, citations, coverage per target and run provenance
  ride in the cell's `detail`.
- **Migration.** Hydrating `requirement_registers` folds every mapping —
  `Documents/.requirements/*.json` and the native store slice 1's predecessor
  wrote — into one register per source document, `REG-<sha1(source)[:10]>`,
  one coverage column per target set (the complete mapping winning, then the
  newest), and deletes what it read. A migrated verdict whose documents are
  unchanged stays current: `stored_targets_digest` rebuilds the digest from
  the hashes the mapping stored. A source whose mapping never finished is
  marked incomplete, and the next registration appends the requirements it
  lacks. `requirement_mapping` is gone as a kind; `document_requirements` keeps
  extraction, retrieval and the targets digest.
- **The matrix reads registers.** `planning.rcm`'s `requirement_mappings`
  source (the id is unchanged) is `requirement_registers.planning_summary`:
  every register's answered requirements, gaps first, each with its answers
  by column title. An auditor's cell always counts; a model's only while
  current. Each register reports `rows_omitted` beside what it supplied.
- **Transitional.** The Documents tab's mapping panel was served through
  `gap_view`, the old summary shape; slice 3 removed both.
- `file_types`: `requirement_register` is produced by
  `documents.requirements_registered` and revised by
  `documents.requirements_mapped`.

**4d slice 3 (built 5 December 2026): the register page.**

- **Where.** `/workspace/<id>/registers` (destination `registers`, `?register=`
  the open one), listed under planning beside the matrix for now — both are
  criteria files, and the record is due to be reorganized. It is the
  `requirement_register` kind's viewer.
- **The page** (`components/registers/`). A rail of registers, each with how
  many of its requirements are answered and the regulation it came from. The
  open register is a grid: the requirement (headed by section runs), a cell
  per column, and the result, outlined when the linked tests decided it
  because nothing was answered. A result cell is chosen from its scale; a text
  cell is typed in place. Opening a row shows the requirement's fields and the
  regulation's passages, the linked tests, and per result column the answer,
  its note (the *gap* on an assessment column) and — where the model filled
  it — its reasoning and the clauses it cited, each opening the document at
  its page. Filters (not met, partly met, met, n/a, unanswered, out of date)
  are counted by the predicates that filter them (`registerStatus.ts`).
  Registers are created, renamed, deleted, imported and exported here;
  columns are added, renamed and removed in one dialog; requirements are
  added, edited and removed.
- **Gap assessment from the page.** *Assess a regulation* starts from a
  regulation (the run makes its register); *Gap assessment* on an open
  register assesses its requirements against the documents chosen. Each
  assessment column has a strip saying what it is judged against, how many
  cells are judged, out of date or the auditor's, with *Finish* / *Bring up
  to date* (the owed cells) and *Assess again* (every model cell; the
  auditor's stay). A model's cell is marked, and marked again when it is out
  of date. The run opens in the assistant drawer and the page refreshes as
  cells commit.
- **Backend.** `POST /registers/assessments` (moved from
  `/documents/requirement-mappings/runs`) takes `register_id` or a
  regulation's `source_document_id`; the old list, get and delete endpoints
  and `gap_view` are gone. A register is served with each item's
  `cell_states` on its assessment columns and, per assessment column, its
  summary and target documents (`assessments`).
- The Documents tab's *Requirement mapping* button is now *Gap assessment*
  and opens this page; `RequirementMappingPanel.vue` is deleted.

**4e design (5 December 2026): make a file current.** Three slices.

- **(1) A request names a file.** `agent/file_graph.py` turns file ids
  (`planning.apm`, `rcm.default`, `finding.default`, `report.default`,
  `requirement_register.<id>`, …) into the outcomes that write them — every
  writer of the file's kind in one workflow (`file_types.writers` ∩ the
  registry) — and the run carries `current_files` in its context. Under it
  `materialize` **plans from the file backwards and stops at what is
  satisfied**: a capability whose own readiness is satisfied and not stale
  is reused *and its dependencies are not walked*, so an imported RCM leaves
  the memorandum, the cycle and the document reading behind it alone; a
  capability that must run pulls its dependencies in, to a fixed point (a
  dependency scheduled late can reschedule a satisfied reader through
  `invalidate_on`, which pulls in *its* dependencies). And **an unstamped
  artifact is never `parent_rescheduled`**: it was made by hand or
  imported, read nothing, and a producer rewriting its would-be parent is
  no reason to redraft it. Both rules apply only under `current_files`;
  every other request plans exactly as before, which is what keeps the
  controls audit behaving as today. Entry points: a `files` argument on the
  loop's `plan_outcomes` and `run_outcomes`, and `GET`/`POST
  /engagement/current` (preview, run).
- **(2) The criteria-source declaration.** A manifest field,
  `criteria_sources`: the criteria file ids the engagement's findings
  register and report draw on (`rcm.default`,
  `requirement_register.<id>`). Not in the planning context, which is the
  memorandum's hashed parent. Absent, it is every criteria file that holds
  items, and `rcm.default` when none does — today's behaviour. Only a
  declaration excludes anything, since an undeclared engagement may be
  part-way to a matrix it has not drafted. Declared, it (a) excludes from a `current_files` plan the producers of criteria
  kinds it does not name, so "make the report current" on a checklist
  engagement never drafts a matrix, and (b) is the report's criteria scope.
  The "methodology declaration" it replaces was never built; this is all
  that is left of it. `GET`/`PUT /engagement/criteria-sources`.
- **(3) The record's phases from the file graph.** A capability's phase is
  the place of the kinds it writes: criteria providers and planning are
  *planning*, procedures and their outcomes *fieldwork*, findings and the
  report *write-up*, inputs *sources*; the domain table stays as the
  fallback for a capability that writes no file. The record draws only the
  rows the report's file closure reaches under the declaration, so a
  register-only engagement shows its registers, the fieldwork, findings and
  the report instead of an empty memorandum, cycle and matrix; registers get
  a row of their own.

**4e built (5 December 2026).** All three slices, with two departures from
the design above.

- **The walk stops only at an unstamped file.** The design stopped at any
  satisfied capability. Probed on an engagement with an imported matrix, that
  stopped at `fieldwork.executed` — satisfied because it had no tests to run —
  and never reached `tests.specified`, which the matrix's row still needed.
  What a file "made however it was made" means is *unstamped*: it records no
  parents, so what it would have been made from is no need of this request on
  its account. A satisfied, stamped capability is walked through as before.
  No fixed point is needed: whether a capability is walked depends only on
  its own readiness. On that engagement "bring the report up to date" keeps
  the matrix and schedules the memorandum (the report reads it), the cycle
  and the tests; asked by outcome, the same request redrafts the matrix.
  "Bring the matrix up to date" runs nothing.
- **Only a declaration excludes.** An undeclared engagement holding a
  register and no matrix may be part-way to one, so it is planned and drawn
  as a controls audit; declaring sources (the registers page's *Choose*, or
  `PUT /engagement/criteria-sources`) is what leaves the matrix, the cycle
  and the cycle-ruleset approval out of a `current_files` run, hides the
  matrix, cycle and working-paper rows on the record, and stops a stage
  being shown as waiting for them.
- The loop reaches it as a `files` argument on `plan_outcomes` and
  `run_outcomes` rather than a fifth tool (each definition is paid on every
  turn). The report's criteria are `criteria.items(files=sources)`.
- Phases: `engagement.PHASE_OF_KIND`, the earliest phase among the kinds a
  capability *produces*, else its domain. Two capabilities move: making a
  register is planning, and defining document tests is planning (as writing
  any test is). The registers' row is drawn once one exists, holds its own
  state rather than the regulation pipeline's readiness, and carries the gap
  assessment's account (`_FILED_UNDER`).
- Not done: a "make current" button anywhere in the UI (the record's rows
  still request outcomes); the home card's phases (`engagement_progress`)
  are untouched; `tests.specified` still reads "0 RCM rows need…" as
  missing on an engagement without a matrix, and stages with nothing to do
  run and say so.

**4f design (5 December 2026): the RCM native, and several of them.** Three
slices, each leaving the controls audit as it is.

- **(1) Matrices as native files.** A matrix other than the default is a
  native file (`rcm_files`, a row in the `files` table and its content under
  `Files/Risk and control matrices/`), named `rcm.<MTX-id>`; its rows stay
  rows in `Planning/RCM/` and carry `file_id`, and a row without one is in
  the default matrix, `rcm.default`, which needs no record. A matrix is
  created, renamed, imported into, and deleted once empty; a row moves
  between matrices. The criteria items, the file listing, the declaration and
  the report already speak file ids, so they read each matrix as its own
  file. **Drafting stays in the default matrix**: `planning.rcm_ready` reads,
  matches and redrafts only default rows, so a second matrix is imported or
  written by hand and is never revised by a draft of the first. Tests,
  fieldwork, roll-up and findings run over every matrix's rows, as they run
  over every row today.
- **(2) A cycle per matrix.** The cycle and its rulesets move into their
  matrix (the default's from `planning["cycle"]`), `planning.cycle_ready` and
  `planning.rcm_ready` expand one unit per matrix, and a row's tests read its
  own matrix's cycle and effective ruleset. This is where several matrices
  become drafted rather than imported.
- **(3) Scope.** A matrix records the tables, documents and memos it covers,
  and the memorandum's analytics section draws on the memos in scope.

**4f slice 1 built (5 December 2026).** `app/rcm_files.py` holds the
matrices: `instances` (the default first, each with its row count),
`create` / `update` / `delete` (the default can be neither renamed nor
deleted, and another only once empty), `move` (a row keeps its id, tests and
findings), and `import_rows` (a workbook row whose id is known is updated where
it stands, as a re-imported export always was; any other row with a risk is
added to the matrix, unstamped). The store is `workspace.rcm_files`;
`add_rcm` takes a `file_id` and refuses one that names no matrix.

- **Files and criteria.** The artifact index carries a non-default row's
  matrix (`file_instance`, `file_title`), so `engagement_files` lists
  `rcm.<MTX-id>` beside `rcm.default` with its own members and title.
  `RcmProvider` stamps each item with its matrix's file id, `present_sources`
  names every matrix that holds rows, and the declaration accepts any matrix,
  so a report can be written over the client's matrix alone. Declaring only a
  second matrix still declares the `rcm` kind, so nothing is excluded.
- **Drafting reads the default matrix only.** `rcm_files.drafted_rows` is what
  `planning.rcm_ready` and `planning.rcm_revised` count and expand over, what
  `match_rcm_revision` matches against (by id or semantically), what the
  `rcm_current_row` context candidates are, and what the coverage warnings
  (`unowned_themes`, `weakly_owned_themes`, `untested_population_rows`) read.
  `file_graph` answers a request for another matrix with a note that nothing
  in a workflow drafts it, and runs nothing.
- **Routes.** `GET /rcm?file=`, `GET`/`POST /rcm/files`,
  `PATCH`/`DELETE /rcm/files/{id}`, `POST /rcm/files/{id}/rows`,
  `GET /rcm/export?file=` (named after the matrix), and `POST /rcm/import?matrix=`
  (needs a `risk` column; without `matrix` the import updates known rows only,
  as before).
- **The page.** `planning/RcmMatrices.vue` draws a switcher on the RCM page
  once there is a second matrix, with a note that the agent drafts only the
  default, and a menu to import into, rename, delete or add one ("New matrix"
  is also in the page's menu). The strip, the stages, the filters and the list
  read the matrix on screen; the row drawer moves a row between matrices.
  Tested in `tests/test_rcm_files.py`.
- Not done: the cycle is still the engagement's one cycle, so a second
  matrix's stages are the default's step names (slice 2); a matrix records no
  scope (slice 3); the record's RCM row and the home card count every matrix
  as one.

**4f slice 2 split (5 December 2026).** The cycle is not one field: the
shape names the steps a row's `process` is chosen from, and the ruleset
written with it binds document types to those steps for linking, vouching and
the evidence the tests are written against — `cycle_rulesets.effective` alone
has two dozen readers. Moving all of it into the matrix at once would move
the evidence pipeline with it, so slice 2 is three steps, each leaving the
default matrix exactly as it is:

- **(2a) A matrix's own shape.** A matrix other than the default holds its
  cycle shape in its record (the default's stays `planning["cycle"]`),
  validated by the same `validate_cycle` and stamped as the auditor's. A
  workbook imported into a matrix with no shape gives it one, the rows'
  processes in the order they appear; the page reads the matrix's own steps
  for its stages and ordering, and the steps are edited from the matrix's
  menu. Steps only: no roles, so no rules and nothing for linking to read.
- **(2b) Drafting per matrix.** A matrix may be created to be drafted, with
  its title and description as the focus; `planning.cycle_ready` and
  `planning.rcm_ready` expand one unit per drafted matrix, the default's unit
  ids unchanged, and its rows land with its `file_id`. Its cycle turn
  proposes no rules until 2c, so its tests are document questions.
- **(2c) Rulesets per matrix.** A ruleset records its matrix (absent: the
  default), approval supersedes within it, `effective(ws, matrix)` keeps the
  default for every reader that does not name one, and the paths that serve
  one row — test generation, a cycle test's execution, the gate — pass the
  row's matrix.

**4f slice 2a built (5 December 2026).** `rcm_files.cycle(ws, matrix)` is a
matrix's shape — `planning["cycle"]` for the default, `content.cycle` on
another's record — and each matrix summary carries it. `set_cycle` writes
another's steps through `validate_cycle`, refuses the default (designed on the
cycle page, with its rules) and any role or population, and stamps the shape
as the auditor's; `PUT /rcm/files/{id}/cycle` is its route. `import_rows`
gives a matrix with no shape one from the rows it added (`cycle_from_rows`:
the processes in the order they appear, `None` past twelve steps or a
sixty-character name, since a step cut short is no longer its rows' process)
and says how many steps it took (`cycle_steps`). On the page the stages list
and the grid's order read `matrixCycle`, and a non-default matrix's menu has
"Edit stages" (one step per line, prefilled from its steps or its rows'
processes). Tested in `tests/test_rcm_files.py`. Nothing drafts, links or
vouches against another matrix's steps yet: that is 2b and 2c.

**4f slice 2b and 2c built (5 December 2026).** Built together, so a drafted
matrix's cycle proposes rules from the start rather than waiting on 2c.

*Drafting (2b).* A matrix is created `drafted` or not (`POST /rcm/files`,
toggled by `PATCH`); `rcm_files.drafted_instances` is the default plus every
drafted record, and `focus` is a non-default matrix's title and description.
`planning.cycle_ready` and `planning.rcm_ready` expand one unit per drafted
matrix whose readiness is not satisfied — `cycle.<MTX>` and `rcm.<MTX>`, the
default's still `cycle` and `rcm`, falling back to the default's unit when a
forced or invalidated stage has nothing pending — and readiness combines them,
the most urgent first, each reason prefixed with the matrix's title and the
pending ones listed in `details["matrices"]`. A binder takes its matrix from
the unit id, gives the worker a `MATRIX FOCUS` block (only for a non-default
matrix, so the default's prompt and proposal hashes are unchanged), and checks
the commit against that matrix's own readiness. A drafted cycle is stored in
the record (`store_drafted_cycle`) under its own ref, `planning:cycle.<MTX>`,
projected by `artifact_hashes`; its rows are parented on that ref, land with
its `file_id`, and are matched against its rows only, so drafting one matrix
never revises another. A focused matrix's RCM unit skips the memorandum-theme
and population warnings, which are the default's coverage. `set_cycle` no
longer refuses roles or populations, so editing a drafted matrix's stages keeps
what the agent bound to the steps kept by name. In the file graph a drafted
matrix is made current by `planning.rcm_ready`; an undrafted one still says
nothing in a workflow drafts it. The page's create dialog asks who writes the
matrix, requires a description for a drafted one, and hides the workbook
import.

*Rulesets (2c).* A ruleset records `matrix` when it is not the default (outside
`ruleset_hash`, so existing hashes stand). `validate`, `save`, `approve`,
`is_current` and `list_rulesets` take the matrix; approval supersedes only
within it; `effective(ws, matrix)` keeps the default for every reader that
names none, and `effective_beside(ws, record)` answers for a record's own
matrix. `tests.cycle_ruleset_approved` gates the default plus every matrix with
rulesets, one auto-mode unit per matrix with a pending proposal. Test
generation's transaction manifest (`cycle_linking.candidate(ws, matrix)`), a
cycle test's build and supersession check, and the unanswerable-requirement
notes read the row's matrix. A matrix's cycle and rules are members of its own
file (`rcm.<MTX>`) in the engagement files and the artifact index.

Tested in `tests/test_rcm_files.py` (a unit and commit per drafted matrix,
rows that never cross matrices, approval per matrix, the gate in auto mode
only, a row's test reading its matrix's rules, the file membership).
Still default-only: the cycle page and graph, `planning.rcm_revised` and
`planning.change_assessed`, and the vouching cause on the record. A matrix
records no scope (slice 3).

**4f slice 3 built (5 December 2026): scope.** A matrix other than the
default records what it covers — `content.scope`, `{tables, documents,
memos}`, set on create or `PATCH /rcm/files/{id}` (`scope` replaces it whole;
`{}` covers everything again). Every id must be in the engagement when it is
written; one that leaves later is dropped as the scope is read, and a kind with
nothing left is no longer narrowed, never narrowed to nothing. The default has
no scope: it covers the engagement.

- **Drafting reads it.** `cycle_scope` and `rcm_scope` take the matrix: its
  tables' columns, profiles and small-table rows, its documents (intersected
  with any the run curated), and, for the cycle, the schemas of the evidence
  types its documents hold. The binders narrow the unit inputs the same way —
  `document_types` counted over its documents, the joins between its tables,
  the data map's dated steps over its tables — and carry `matrix_scope`, so a
  changed scope is a new proposal. The default's inputs are what they were.
- **The memorandum, per matrix.** `rcm_files.scoped_memos`: the memos a
  matrix names; else, where it names tables, the memos written over those
  tables alone (the engagement-wide memo covers more than the matrix does, so
  it is not among them, and the list may be empty); else every memo.
  `apm_analytics.for_model(keep=…)` drops the other memos' blocks, and their
  subsection titles, from the digest a drafting turn reads, and says no memo
  covers the matrix's data where none of its memos is in the memorandum. The
  memorandum itself still takes every memo.
- **Currency.** A drafted cycle records the scope it was drafted for
  (`scope_sha1`, by `store_drafted_cycle`); `matrix_cycle_readiness` holds it
  stale when the scope moves, and the rows written against it follow.
- **The cycle page per matrix.** `GET /planning/cycle/graph?matrix=` and
  `GET /cycle-rulesets?matrix=`; the graph draws only that matrix's rules (the
  default's graph had been picking up another matrix's latest proposal). The
  page draws a switcher once a second matrix has a cycle, saves another's steps
  through `PUT /rcm/files/{id}/cycle`, and reviews its rules alone.
- **The page.** The matrix dialog has a "Covers" field: tables, documents and
  memos, each empty for every one.

Tested in `tests/test_rcm_files.py` (the scope recorded and validated, memos
following tables, drafting context narrowed, the memorandum read per matrix,
a changed scope staling the cycle, the graph and rulesets per matrix).
Still engagement-wide: test generation's evidence documents for a scoped row,
`schema_basis` (a schema induced for a type outside the scope still stales the
cycle), `planning.rcm_revised` and `planning.change_assessed`, and the
record's RCM row and home card, which count every matrix as one.

**4f leftovers closed (5 December 2026).** Four of the five gaps above; matrix
revision stays default-only until an engagement needs it.

- **A scoped row's tests.** `test_generate_scope` narrows the stage's shared
  candidates to the row's matrix: its tables, its documents, and the evidence
  types and schemas its documents hold. A type's count stays the engagement's,
  since a document step names a type and runs over every document of it.
- **The schema basis.** `cycle_rulesets.schema_basis(ws, matrix)` digests the
  schemas of the types a matrix's documents hold, so a schema induced for
  evidence outside its scope leaves its cycle current. Stamped and compared per
  matrix; the default's is every type, as before.
- **The record.** With several matrices the planning phase's issues name each:
  one holding no rows yet, and each one's rows without a test. The summary says
  how many matrices the rows are in, and the phase carries `matrices`. One
  matrix reads exactly as before.
- **The vouching cause.** `_unvouching_matrix` picks the matrix whose rules
  name an unvouched type, else the first asking for transaction-cycle evidence,
  else the default, and the cause is that matrix's own (its attributes, rules
  and effective ruleset), named in the sentence and in `details["matrix"]`.
- **The rules review.** `GET /cycle-rulesets` carries `matrix_titles` once
  there are several matrices; the review on the Document Tests page labels each
  ruleset with its matrix.

Tested in `tests/test_rcm_files.py`.

### Alongside

- **The quick fixes** from [tool-loop-evaluation.md](tool-loop-evaluation.md)
  (the criteria resolver, the test-generation validator coercions, the
  reference-table exemption) stay valid: they sit in built-in capabilities that
  survive the restructuring unchanged. They take hours, do not conflict with
  the framework work, and can go first.
- **Fill the knowledge-pack slot** — no framework needed.
- **A backend Word writer and connectors** arrive with the skills that need
  them.

**The proof point is step 5.** If a branch-visit checklist audit runs end to
end without touching a code path that knows about the RCM, the framework is
general. If it does not, step 2 is not finished.

## Open questions

- **Findings across sources.** When a findings register draws on an RCM and
  five checklists, is a finding tied to one source's item, or can it span
  items from several (the same weakness at three branches)? Consolidation
  already merges exceptions; whether it merges across sources is open.
- **One report or several.** Can one engagement issue a report per instance
  (a letter per branch) as well as one overall, and is that two report files
  with different needs?
- **File-type versioning.** What happens to files in flight when a kind's
  contract changes (a new required column, a widened `criteria` interface)?
  Pin the contract version on the file and migrate on request is the likely
  answer, mirroring how frozen document schemas behave.
- **Who may change a starter file set or a kind's templates** — any auditor, or
  an owner per firm — and how changes are reviewed in multi-user mode.
- **Offline fieldwork.** Branch visits often happen without a connection; does
  checklist fieldwork need an offline client, or is upload-afterwards enough?
- **Engagement record.** How the record view moves from today's fixed phases
  to the file graph's layers without losing the readiness detail it shows now.
- **Existing workspaces.** Whether step 3 migrates existing RCM workspaces or,
  as with `SCHEMA_VERSION` 3, starts fresh and keeps old workspaces readable.
- **Skill sharing between firms or teams**, and whether skills can depend on
  other skills.
