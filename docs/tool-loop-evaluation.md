# Tool loops for artifact generation: an evaluation

Most audit artifacts are written by one bounded worker turn: the context is
resolved from a declared preset, the model answers once, a validator checks the
answer, and up to two repair turns correct it (`agent/workers/model.py`,
`MAX_REPAIR_ATTEMPTS = 2`). The question this document answers is whether
those workers should become tool-enabled loops instead, where the model fetches
what it needs and checks its own work before submitting, and whether that
would make the artifacts better or the runs more robust.

**Short answer: no, not now.** The planning one-shots (APM, cycle, RCM) almost
never fail, and the most frequent RCM quality warning turns out to be a defect
in our own citation checker rather than in the model's grounding. A loop would
not fix that.

Over all workspaces, test generation looked like the one place a loop would
pay: it named columns, populations and schema fields that do not exist, and a
repair that rewrites the whole response fixed one wrong name and brought in
another. Most of that was `gpt-4o`, which will not be used further. With it set
aside (see *Without gpt-4o*), the model's own output fails 3 of 117
test-generation units, all in one September run, and none of the 60 units
generated in November. A tool loop is technically viable, but nothing is left
for it to fix that a deterministic change does not fix more cheaply. It is
deferred, and R5 states the conditions that would bring it back.

The findings below were first written over every workspace, `gpt-4o`
included. *Without gpt-4o* recomputes them.

Every file path below is under `backend/app/` unless it says otherwise.

## The evidence

All recorded model calls, run records, context manifests and committed RCM rows
in the local workspaces were read on 1 December 2026. The workspace
`procurementsol_phase1test`, a copy of `procurementsol` made later, is left out
so nothing is counted twice.

| Workspace | Model | Calls |
|---|---|---|
| procurementsol | `gpt-6.1-sol-2` | 197 |
| test | `gpt-6.1-sol-2` | 124 |
| procurement | `deepseek/deepseek-v4.1-flash-1017` (110), `gpt-4o-Audit` (3), `mistral-medium-3-5` (1) | 114 |
| treasury | `deepseek/deepseek-v4-flash-0731` | 91 |
| procurementazure | `gpt-4o-Audit` | 75 |
| expenses | `deepseek/deepseek-v4-flash-0731` | 41 |
| **total** | | **642** |

There were 52 runs. All 52 ran on the workflow engine (38 completed, 6 completed
with failures, 4 completed with open items, 3 cancelled, 1 failed). **None ran
on the `agent` engine.** Sources read:

- `telemetry.db` → `llm_calls`: request and response, usage, finish reason. A
  call is a repair if its request carries an assistant turn.
- `telemetry.db` → `run_events` of type `warning`.
- `AgentRuns/*/run.json` → `workflow.stages[].units[]`: status, attempts and
  error.
- `AgentRuns/*/contexts/*.json`: the content-free context manifests, with their
  selections, omissions and truncations.
- `Planning/RCM/*.json`: the committed rows.

### Where units fail

| Capability | Units | Needed a repair | Failed after the allowance |
|---|---|---|---|
| `planning.apm_ready` | 3, plus 1 cancelled | 0 | 0 |
| `planning.cycle_ready` | 5, plus 1 cancelled | 0 | 0 |
| `planning.rcm_ready` (three calls per unit) | 6, plus 1 cancelled and 1 cut off by a server stop | 0 | 1, an ambiguous revision match in the executor, not the model |
| `findings.drafted` | 49 | 0 | 1, support validation (a duplicate observation) |
| `documents.*`, `fieldwork.document_qa`, report sections | ~300 | 0 | 0 |
| `analysis.summarized` | 3 | 2 | 0 |
| `analysis.definitions_ready` | 6 authoring units | — | 1 (`gpt-4o`) |
| `documents.evidence_read` | 20 | — | 3 (all `gpt-4o`) |
| **`tests.specified`** | **127** | **46 (36%), 56 repair calls** | **11 (8.7%)** |

`fieldwork.executed` also has 37 blocked units, but they are blocked on
evidence (`document_test_awaits_evidence`, or schema fields the engagement does
not hold), not on a model turn.

## Findings

### 1. The planning one-shots are structurally reliable

The APM, the cycle and the RCM committed on every run that was not cancelled,
with no repair turns. Their context bundles are small: 10–19k tokens for the
RCM and about 10k for the APM, with nothing cut for budget. The stage-by-stage
decomposition in `docs/rcm-generation-redesign.md` (risks, then controls, then
attributes, each with its own repair routing) already did what a loop would be
asked to do for these artifacts: split the job so that one defect does not cost
the whole output.

What remains on these artifacts are warnings, not failures. Findings 2 and 3
are about those.

### 2. The most frequent RCM warning is a checker defect

The RCM warnings recorded, by class:

| Warning | Events | Workspaces |
|---|---|---|
| criterion "matched no supplied sentence, so it carries no citation" (`criteria_unresolved`) | 21 | procurementsol 15, procurementazure 6 |
| criterion "matched no supplied sentence and was cited from its marker alone" (`criteria_unverified`) | 23 | treasury 23 |
| control "states that a system enforces something" | 13 | procurement 5, treasury 5, expenses 3 |
| "states several failures in one risk" | 3 | procurementsol 2, procurementazure 1 |
| planned risk theme with no row | 6 | expenses 6 |

The two criteria classes read as grounding failures, as if the model quoted
policy text it was never given. When traced back to the source text, the model
had quoted the policy **word for word**. The resolver failed to find a sentence
it had in hand, through two separate mechanisms.

**Paragraph-level markers.** `rcm_sentence_index`
(`agent/workers/planning.py:909`) indexes a sentence only if that sentence
carries a `[cN]` marker (`if not markers: continue`, line 923). Document
summaries put their markers after the *last* sentence of a paragraph:

> The requisitioning department raises an ERP Purchase Requisition specifying
> the requirement, … Procurement reviews completeness and records verification.
> The procurement approver must differ from both the requester and verifier; …
> Verification and both approvals are recorded with identity and approval date.
> [c7] [c8] [c9] [c10] [c11]

Only the fourth sentence enters the index. On `procurementsol`, RCM rows 1, 2
and 3 quoted sentences one, two and three exactly, and all three were flagged
`criteria_unresolved` and committed without a citation. Over the whole matrix,
**15 of 24 quoted criteria lost their citation** this way. On
`procurementazure` it was 6 of 6.

**Chinese text.** The treasury policy is in Chinese, written as
`…与录入时间的区别 [c3]。`, with the marker *before* the full-width stop:

- `_normalized_quote` replaces the marker with a space (line 886), so the
  supplied sentence becomes `…区别 。` while the quote reads `…区别。`, and the
  exact substring test fails.
- The fuzzy fallback compares sets of whitespace-separated words, and a
  Chinese sentence is one "word". Its overlap is therefore zero.
- `_SENTENCE_END` (line 872) splits only on `[.!?]` followed by whitespace, so
  `。` never ends a sentence.

Every quote therefore fell through to the hint and was flagged
`criteria_unverified`: 23 warnings on rows whose quotes were correct.

Together that is **44 of the 66 RCM warning events**. They are false alarms.
They train the auditor to ignore the warning lane, and they strip citations from
correctly grounded rows. No tool loop changes either outcome: the fix is
deterministic and belongs in the resolver.

### 3. The remaining RCM warnings are judgement, not lookup

- **"System enforces"** (13): the regex in `_control_flags` flags phrasing that
  the existing code comment says "is right about as often as it is wrong".
  A loop with `search_documents` could check the claim against the policy, but
  the policy is already in the bundle as a summary. The gain is marginal, and a
  wider `documents` representation for planning-category documents would buy
  it more cheaply.
- **Uncovered themes** (6, all on one expenses run) and **several failures in
  one risk** (3) are drafting judgement. A second look might catch them, but a
  loop's second look is the same model with the same blind spot. The gate
  already reports them, and `planning.rcm_revised` already gives the auditor a
  one-sentence fix.

### 4. Test generation is where references fail

`tests.generate` writes executable Polars steps and document steps against the
supplied populations, columns and schemas. It is the one worker that fails
regularly. The 11 failed units, in the validators' words:

| Class | Examples |
|---|---|
| A column that does not exist | `unknown column 'PO_DATE'`; `GRN_ID`, then `RECEIPT_GRN_ID` |
| A population no step declares | "a control attribute names population '03_claim_line_items' and no data step declares it" (the most common) |
| A document type with no schema | "names 'goods_receipt', a type this engagement holds no schema for" |
| A step read through the wrong grain | "declares population 'requisitions' but reads 'po_data_requisitions_joined'" |
| Shape | "the response must be a JSON object with a `tests` array" (15 repair calls); `source must be 'data' or 'document'`; `code must be non-empty`; one unparseable JSON |

Two patterns in the repair sequences matter more than the classes:

- **Whack-a-mole.** Each repair returns "the complete corrected JSON object",
  and the model regenerates every test to fix one. The recorded sequences show:
  - `GRN_ID` fixed, then `RECEIPT_GRN_ID` invented.
  - `source` fixed, then `title`, `objective` and `steps` empty.
  - The population fixed for `02_expense_claims`, then broken for
    `03_claim_line_items`.

  The validator was right every time. The repair contract undid the parts that
  were already right.
- **The information was available, but not before the answer.** The
  `PO_DATE` error itself named the six tables that carry the column. The model
  needed that lookup while it was writing the step, not after submitting the
  whole response.

#### Why the schema errors happen when the schemas are in the context

The failed `gpt-4o` units on `procurementazure` (run `20261120-044821-b71375`)
were checked against their context manifests and the responses they returned.
Their "schema" errors have three different causes, and only one of them is the
model failing to use what it was given.

**The table schemas were supplied, but the model used a column on the wrong
table.** The unit for `RCM-9D10DA` was given the metadata of 12 tables. It
wrote `tables['requisitions'].filter(pl.col('REQUISITION_DATE') >
pl.col('PO_DATE'))`. `PO_DATE` is a purchase-order column, and `requisitions`
does not carry it. Three properties of the context make that mistake easy:

- **Most of the tables are joins.** 9 of the 12 tables are joins that repeat
  their base tables' columns, and `PO_DATE` appears in 6 of them. The model has
  to track which table carries which column across a dozen overlapping blocks.
- **The obvious fix is refused by a second rule.** Reading `PO_DATE` from
  `po_data_requisitions_joined` breaks the grain rule, because that table has
  one row per PO while the step declared `requisitions` as its population. The
  correct answer is to declare a different population, but the first error
  message names only the missing column, so the model repairs towards the
  second refusal.
- **The selector cap drops base tables before joins.** `table_metadata` stops at
  12 items. In two of the three units checked (`RCM-9D10DA`, `RCM-A94605`) it
  dropped the base table `vendor_master_file` and kept its joined copies. The
  10 `table_metadata` omissions in finding 5 are this cap.

**The document schemas were not supplied, because none existed.** On this run
`evidence_schemas` was empty: "Optional context source is unavailable". The
upstream `documents.evidence_read` stage failed for `gpt-4o`, so
`documents.schemas_stamped` was blocked, and the workspace has no
`DocumentSchemas` folder at all. The run went on to test generation anyway,
because the edge into `tests.specified` is partial by design. But the bundle's
`evidence_types` still listed `goods_receipt`, `purchase_order`,
`payment_voucher` and the rest, each with `records: 0` and `schema_ref: null`.
To the model that reads as "these types exist". The unit for `RCM-A94605` wrote
a document step on `goods_receipt` with fields it invented
(`inspection_details`, `signed_by`, `receipt_date`). The validator refused the
type and asked for `missing_evidence`, which the repair then never wrote.

**"A control attribute names population X and no data step declares it" is not
a schema error.** It is the coverage rule: the RCM row's attribute names a base
table, and the model tested it through a joined table instead. In the unit for
`RCM-6FEBF0`, `vendor_master_file` *was* in the context.

The first two causes are cheaper to fix in what the context declares than with
a tool loop (R3 below). A loop that let the model call `describe_table` would
show it the same overlapping schemas one at a time, and it cannot supply a
schema that was never created.

By model, for the 127 units:

| Model | Units | Needed a repair | Failed |
|---|---|---|---|
| `gpt-6.1-sol-2` | 45 | 5 | 0 |
| `deepseek-v4.1-flash-1017` | 15 | 7 | 0 |
| `deepseek-v4-flash-0731` | 57 | 27 | 6 |
| `gpt-4o-Audit` | 10 | 7 | 5 |

What remains once the context is fixed is the canonical case for tool use: the
artifact must refer to an external structure exactly, the structure can be
queried cheaply and deterministically, and the code can be executed before it
is committed. `analysis.definitions`
already runs each answer before saving it, but only *after* the turn, and drops
what fails instead of letting the model correct it.

### 5. The context is selected lexically, not starved by budget

| Capability | Average tokens supplied | Left out by the selector | Cut by a budget or item limit |
|---|---|---|---|
| `planning.rcm_ready` | 15.4k | 56 documents (lexical miss) | 2 small tables |
| `planning.apm_ready` | 10.2k | 20 documents (lexical miss) | 0 |
| `tests.specified` | 6.5k | 0 | 10 table-metadata items |
| `analysis.definitions_ready` | 5.4k | 0 | 148 (relationship evidence, aggregates) |
| `analysis.register_ready` | 14.9k | 0 | 89 relationship-map items |
| `documents.analysis_generated` | 14.8k | 0 | 87 chunk analyses |

The RCM sees 1–3 of up to 13 documents, and those only as summaries of
0.7–6.5k characters. The policy itself is in the bundle, but as the summary's
paraphrase. One argument for a loop is that the model can pull what the
selector missed. The cheaper alternative is to widen the declared source. The
bundles are a small fraction of every model's window, so it is the selector,
not the budget, that withholds material, and changing a preset keeps the
manifest, privacy and replay contracts intact.

The truncations that do bite are in the reduce and analysis stages
(`documents.analysis_generated` dropping 87 chunk analyses), not in the
artifacts this question is about.

### 6. There is no field evidence that multi-turn tool use works on these providers

- The steering loop (`agent/agent_loop.py`) has **no recorded runs**.
- The assistant's tool loop made 17 calls, and no conversation went beyond one
  tool call followed by an answer.
- Its 3 failures were all configuration or transport: `max_tokens` above
  `gpt-4o`'s 16k ceiling, a 404 from the Azure endpoint, and a DNS failure.

So the providers' tool calling has been shown to *connect*, not to sustain a
multi-step exchange. A redesign that depends on it should first prove it on the
smallest worker that benefits.

### 7. The model dominates the outcome

On `procurementazure` (`gpt-4o`), 5 of 10 test-generation units failed, 3
evidence reads failed, an analysis-definitions unit failed, and 0 of 6 quoted
criteria were cited. Many of its test responses were only 120–450 output
tokens. More turns would give that model more chances to go wrong, not fewer.
On `procurementsol`, the same pipeline with `gpt-6.1-sol-2` failed nothing.

## Without gpt-4o

`gpt-4o` will not be used further, so `procurementazure` (75 calls, all
`gpt-4o-Audit`) is set aside here. That leaves `deepseek-v4-flash-0731`
(expenses and treasury, September), `deepseek-v4.1-flash-1017` (procurement,
November) and `gpt-6.1-sol-2` (procurementsol and test, November).

### Failure and repair rates

Test generation is the only stage with material failures, so it is the one
recomputed:

| Test-generation units | All workspaces | Without gpt-4o | November runs only |
|---|---|---|---|
| Units | 127 | 117 | 60 |
| Needed a repair | 46 (36%) | 38 (32%) | 12 (20%) |
| Failed | 11 (8.7%) | 6 (5.1%) | 0 |
| Failed on the model's output | 11 | 3 (2.6%) | 0 |

The six failures that remain:

| Run | Cause | The model's? |
|---|---|---|
| expenses `20260907-044521-dacd89` | unparseable JSON after three attempts | yes |
| the same run, two units | population `03_claim_line_items` never tested at its own grain | yes |
| treasury `20260907-080639-b0bfe2`, `20260907-092158-aa16b7` | "A population may read at most 12 fields": a limit the executor applies at commit and the validator never checks, so no repair turn ever saw it | no: validator and executor disagree |
| treasury `20260921-071509-0ce7a3` | "Document Test 'DT-BCF6AC19' has final-result items and cannot be re-specified": the stage scheduled a rewrite of a test that already had results | no: scheduling |

All three model failures came from one run on 7 September, on
`deepseek-v4-flash-0731` and on test-generation code that has changed since.
The November runs failed nothing:

- `gpt-6.1-sol-2` needed a repair on 5 of 45 units, and each one converged on
  its first repair.
- `deepseek-v4.1-flash-1017` needed a repair on 7 of 15, and all seven converged
  within two.

Across every capability there are about 800 settled units, 8 of them failed,
and 3 of those failures were the model's. Evidence reading and analysis
definitions failed only on `gpt-4o`, so they have none left. Of the 59 RCM
warning events that remain, 38 (64%) are the citation checker's false alarms
from finding 2.

### Tests that pass the checks but are weak when run

Failures are only half the question. The other half is a test that passes
generation, commits, and then tests less than it says. That is the defect a
dry-run tool would catch and a validator cannot. So the data-test engine's own
execution-time checks (`data_tests.py`, `semantic_valid`) were read for every
agent-written data test in the November workspaces.

- **8 of 51 generated tests** were marked `semantic_valid: false`: 4 of 18 on
  procurement and 4 of 33 on procurementsol.
- **4 of them carry only one issue**: "compares VERIFIED_BY_ID to
  SUPERVISOR_APPROVAL_ID, but the two columns share no value … the comparison
  can never match". The columns do share one ID space (staff numbers
  1001–1051). They hold disjoint sets of people because different staff hold
  the two roles. For a segregation-of-duties test, that is the passing answer,
  written correctly. These read as false positives of the engine's heuristic,
  not as weak tests.
- **The other 4 also carry "steps excepted the same rows"**: two conditions
  that never disagree, such as a missing approver ID and a missing approval
  date. That is redundant, not wrong.
- **Many generated tests duplicate one another across rows**: 16 of 33 on
  procurementsol and 5 of 18 on procurement, by the redundancy check. That
  comes from one unit per RCM row running in parallel without sight of its
  siblings. A loop inside each unit would not change it.

So the execution-time evidence does not show a class of silently wrong tests
that a loop would fix. If the redundant conditions are worth removing, the
cheap fix is to run the engine's semantic checks during generation validation,
and hand their messages to the repair turn as the validator's other errors are.
That is a deterministic dry run, not a model-driven loop.

### Is a tool loop still viable?

Technically, yes. `gpt-6.1-sol-2` calls tools, and its usage shows the prompt
being written to the provider's cache (`cache_write_tokens`), so repeated turns
would cost less than their raw size suggests. But without `gpt-4o` there is
almost nothing left for a loop to fix:

- **Hard failures:** none in 60 November units, and 3 of 117 overall, all in
  one September run.
- **Repairs:** 20% of November units, converging on the first or second
  attempt.
- **Execution-time weaknesses:** a heuristic false positive and redundant
  conditions, neither of which a loop addresses.

Every remaining defect has a deterministic fix: the citation resolver (R1), the
two commit-time refusals moved into the validator (R2), and the column index
(R3). The loop (R5) is deferred, with the conditions that would bring it back.

## What a loop would cost here

These are constraints of this codebase, not general objections:

- **The context manifest.** Today a unit's manifest records every source it was
  supplied, under `ContextPrivacy`, before the call. Tool results would have to
  go through the same resolver and privacy decisions and be appended to the
  manifest. Otherwise a second, unmanifested path to the model would sit beside
  the declared one.
- **Replay.** `LLM_REPLAY` answers by exact request, else by the same step and
  refs. A loop's later turns embed earlier tool results, so they replay only
  against the same workspace state. That holds for deterministic tools, but it
  must be designed for.
- **Resume without re-billing.** The pipeline persists a proposal before
  commit so a crash does not re-bill. A loop needs its conversation persisted
  turn by turn, as the steering loop does with `conversation.json`.
- **Budget and latency.** On a loop turn the tool definitions are about 40% of
  the request (the steering loop's own measurement). The RCM already takes
  2–5 minutes over three calls, and one turn per lookup multiplies that.
- **Measurement.** `docs/rcm-generation-redesign.md` measured the noise floor of
  a single regeneration at up to 34 points on a byte-identical call. A loop
  adds variance in the order of lookups as well as in the text. Only
  gate-enforced properties can be read off one run.

## Recommendations, in order

### R1. Fix the criteria resolver (deterministic, small)

In `agent/workers/planning.py`:

- Attribute a paragraph's trailing markers to every sentence of that paragraph
  that carries none of its own. Mark these with a lower confidence than an
  own-sentence marker, so that a quote of an unmarked sentence resolves to its
  paragraph's citation instead of nothing.
- End a sentence on `。！？` as well as `.!?`, with or without following
  whitespace.
- Remove a marker without leaving a space before CJK punctuation, or drop
  whitespace before `。，；：` during normalisation.
- Score the fuzzy match on character bigrams when either side has no internal
  whitespace.

**Measure without a model call:** the recorded RCM requests in `llm_calls`
carry the exact supplied text, and `proposals/rcm.json` carries the quotes.
Re-run `resolve_criteria` over them. Expect `procurementsol` to move from 9 of
24 cited rows towards 24, and treasury's 23 `criteria_unverified` to become
verified matches.

### R2. Make test-generation repairs patch-style

Validate per test. Freeze the tests that pass, and send a repair only the
failing tests with their errors, as the EDA memo repair already does ("returns
only the parts it changes, the rest carried from the draft"). This removes the
whack-a-mole pattern without any tool use.

Two refusals that today happen at commit belong in the validator as well, so
that a repair turn sees them:

- The executor's "a population may read at most 12 fields" limit. Two treasury
  units failed on it after the worker had already succeeded.
- A Document Test that already has final results. The stage should not expand a
  re-specification unit for it at all; one treasury unit failed that way.

**Measure:** replay the 56 recorded repair calls' first responses through the
new validator, and count the units that would no longer need a second repair.

### R3. Fix what test generation is shown

Two changes to the `tests.generate` context, both deterministic:

- **A column-to-table index.** Before the per-table metadata, supply one compact
  listing of which tables carry each column, and what one row of each table is
  (its grain: `requisitions` is one row per requisition, and
  `po_data_requisitions_joined` is one row per PO). This answers in advance the
  question behind the `PO_DATE` and `GRN_ID` failures, and it puts the grain rule
  next to the column choice rather than in a second refusal. When the
  `table_metadata` cap bites, keep base tables before joined tables, since a
  join's columns are recoverable from its bases and the coverage rule demands
  the base table anyway.
- **No document type without a schema.** This one was seen only on `gpt-4o`,
  whose evidence reading failed, so it is lower priority without it. In
  `evidence_types`, either leave out
  a type whose `schema_ref` is null or mark it plainly: no schema, so name it
  under `missing_evidence` and write no document step on it. Also consider not
  expanding document-test generation for a row whose evidence types all lack
  schemas because `documents.schemas_stamped` failed in the same run. That is
  an upstream failure the run should report, not one for test generation to
  write around.

**Measure:** regenerate the 10 `procurementazure` units and the 11 failed units
on the other workspaces. Count the failures in the column, grain and
schemaless-type classes before and after.

### R4. Constrain the closed vocabularies in the response contract

Population names, document types, `source` and `kind` are closed lists known
before the call. Where the provider supports it, put them in the response
schema as enums: `json_schema` `response_format`, or the tool-submission path
`submission_response` already supports. That removes the shape class (15
"must be a JSON object with a `tests` array" repairs) and the population-name
class before a validator sees them.

### R5. Deferred: a bounded check-before-submit loop for `tests.generate`

Deferred. Without `gpt-4o` it has no failures left to fix (see *Without
gpt-4o*). Bring it back if any of these becomes true:

- a model adopted later fails test generation on more than a few per cent of
  units after R2–R4;
- repairs stop converging on the first attempt for the model in use;
- the engine's execution-time checks, run during generation as R2 suggests,
  start rejecting tests that a repair turn cannot fix without exploring the
  data, for example to find which table maps one identifier space to another.

If it is built, this is its shape. Add three tools, none of which returns rows:

- `describe_table(name)`: columns, dtypes, row count, and the category value
  sets already admitted under `allow_table_metadata`.
- `dry_run_step(code, population)`: executes through `sandbox.run` with
  `isolate_python=True`, and returns the result's shape, columns, exception
  count, or the error. It never returns rows, so the context boundary holds as
  it does for `analysis.executed`.
- `check_test(test)`: runs the existing validator on one test and returns its
  errors.

Submission is the existing worker response, and the proposal is persisted
exactly as today. Cap the exchange at about six tool turns and fall back to the
current repair loop when the cap is reached. Record each tool result in the
unit's manifest as a selection, under the same preset permissions.

**Measure:** run it on the same units under replay of the first call, on the
model in use, and compare against today. The measures are failed units, units
needing a repair, tokens and latency; without `gpt-4o` today's figures are
6 of 117 and 38 of 117. Accept it only if failures fall without a latency cost
the auditor would notice.
If it works, apply the same pattern to `analysis.definitions` (run before save)
and `documents.evidence_read` (declared citations and fields).

### R6. Keep the APM, cycle, RCM, findings and report as single calls

If the RCM's document coverage matters, change the declared source rather than
the call shape. Give planning-category documents their full analysis rather
than the summary, or raise the `documents` budget. Measure the share of quoted
criteria cited and the count of "system enforces" warnings.

### Not recommended

A general tool-enabled generator for the planning artifacts: one loop that
reads, searches and drafts the APM or the matrix. The evidence shows no failure
it would fix that R1 or R6 does not fix more cheaply. It would also re-open the
manifest, replay and resume contracts that Phases 4–5 closed, on providers
where multi-turn tool use has not yet been shown to work.
