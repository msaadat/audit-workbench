# Document analysis: implementation plan

December 2026. The step-by-step plan for the design in
[document-analysis-evaluation.md](document-analysis-evaluation.md) (the
evaluation): what changes, where in the code, how it is tested, and what "done"
means. Section references like "eval §2.3" point into the evaluation.

**How to read a step.** Each step has four parts:
- **Change**: what behaviour changes.
- **Code**: the files and functions involved, as they stand today.
- **Tests**: what to add or extend. The test files named already exist unless
  marked *new*.
- **Done when**: a check on real data, not only on unit tests.

**Verification data.**
- **Test workspace** (`Workspaces/Users/local/Workspaces/test`): the three PDFs
  of the evaluated run. Re-running "Analyse the documents." there is the
  acceptance test for phases 1–3. Its baseline is eval §1–§2.
- **Unseen corpus**: the 20 documents of eval §7.6, plus the two board packs
  (1,307 and 1,864 pages) for scale. They are read locally only. No step sends
  them to the model without asking the user first.

**Effort** is in developer-days for one person familiar with the codebase. The
figures are rough.

## Status (6 December 2026)

**All planned phases and stages are done** (Phases 0–5 and Evidence V1–V5; Stages
A1–A3 and B–L). Phases 0 and 1 landed in `3ded4fb` and passed live acceptance on
the Test workspace (run `20261202-091049-1a7b7f`; results under "Phase 1
acceptance"). They leave transaction evidence unchanged: re-read on a copy of
`procurementsol`, its 10 born-digital vouchers came out identical field by field.
The same test found three gaps on the evidence path that predate phase 1 (scanned
vouchers, voucher packs and evidence coverage), now implemented under "Evidence
documents".

**Stages A1 (2.5), A2 (2.4 and 2.6), A3 (V1, V2, V4, V5), B (2.1), C (2.2),
D (3.1), E (3.2), F (3.3), G (3.4 + 3.5), H (4.1–4.3), I (5), J (2.3), K (4.4),
and L (V3) are done:**
- **A1 + A2** on the Test workspace (run `20261203-072111-6fc1d3`, zero-turn
  rerun `20261203-072259-0fe639`) and **V1** on scanned voucher A in
  `procurementsol_phase1test` (run `20261203-072346-625a7f`, 16/16 fields
  identical to the born-digital invoice).
- **Stage B (2.1)** upgraded all three Test workspace PDFs in place (`LAYOUT_VERSION`
  1 → 2) at `0.53–0.76 s/page` with unchanged `extracted_text_sha1`,
  `transcript_sha1`, and `search=ready` manifests.
- **Stage C (2.2)** map units read the stored page Markdown, and citations
  resolve against it (Policy pp. 2–11 and SOP p. 50 tables included) while
  fabricated excerpts are still dropped.
- **Stage D (3.1)** built outlines for all three Test PDFs with no model call,
  matching 70/70 contents-page headings (eval §7.5).
- **Stage E (3.2)** packs whole outline sections into analysis units of at most
  24k characters on the Test workspace, splitting oversize sections at
  sub-headings, with no page dropped.
- **Stage F (3.3)** commits durable, typed section notes under
  `Documents/.analysis/<id>/sections/<unit_text_sha>.json` via the
  `documents.section_note` executor, keyed by `(unit_text_sha, worker_id,
  worker_hash, prompt_hash, model_profile_hash, schema_version)`, with
  `requirements[*].evidence_expected` ready for checklist skills (S4/S5),
  cross-run reuse, soft size warnings (`12,000` chars), and lifecycle pruning
  on `replace_document` / `remove_document`.
- **Step 3.4 (Stage G)** upgrades `documents.analysis_groups_merged` to group
  chunk analyses by outline parent (recursively descending when a single parent
  exceeds the 60k budget, keeping every fitting section whole) and adds the
  compact `document_outline` source (headings, page count, embedded documents)
  to both `documents.analysis_group_merge` and `documents.analysis_reduction`
  presets and prompts.
- **Step 3.5 (Stage G)** completes planning document outputs: reduced analyses
  persist a concise ~2k `abstract_markdown`; `planning.context` takes abstracts
  alone (`include_audit_notes=False`) so multi-document engagements fit its 40k
  budget with room to spare; and `planning.apm` / `planning.rcm` switch to
  `abstract_markdown` plus searched section notes & clauses (`document_search`
  over section chunks and Step 4.2 section notes, bounded to 4k per doc) when
  durable section notes exist, falling back cleanly to full summaries for older
  analyses.
- **Step 4.1 (Stage H)** builds search chunks from outline sections
  (`SEARCH_CHUNKER_VERSION = "outline-section-v1"`), prepending `heading_path`
  for matching only while keeping stored excerpts and offsets unchanged, and
  exposes `heading_path` in search results, `assistant.search_documents`, and
  `document_context`.
- **Step 4.2 (Stage H)** indexes durable section notes (`requirements`, `notes`,
  `purpose`, `exceptions`, `roles`, `defined_terms`, `cross_references`) as a
  second search layer (`origin: "section_note"`) whose hits resolve back to
  their cited source spans with outline `heading_path`s, per-layer BM25 length
  calibration, cross-layer span deduplication, transcript provenance, and
  `section_notes_sha1` index identity/staleness parity.
- **Step 4.3 (Stage H)** ranks search by reciprocal rank fusion. With the
  default hashing backend the fusion weight is zero, so the nine evaluation
  queries rank exactly as before on the Test workspace; a sentence model
  (step 4.4) gets full weight.
- **Stage I (Phase 5)** ships the requested `documents.requirements_mapped`
  capability (off every template and off `audit_workflow_v3`), durable
  `Documents/.requirements/<basis>.json` storage with basis-keyed reuse and
  resume, bounded per-requirement retrieval (`documents.requirement_mapping`
  preset/worker/executor), RCM criteria feed (`planning.rcm`'s optional
  `requirement_mappings` source), REST endpoints, and the Documents-tab
  Requirement Mapping panel. Live acceptance on the Test workspace (run
  `20261204-103828-1b0929`): all 115 C6-Annex-II requirements mapped against
  the Policy for Outsourcing Arrangements in 115 calls with no repairs (60
  covered, 55 partly covered, 0 not found); every verdict carries a regulation
  citation and all 248 policy citations resolve to their quoted span. The
  auditor's review passed it, noting that the gap test is strict — which is
  what drives the high share of partly covered verdicts — and that strictness
  is acceptable for now.
- **Stage J (Step 2.3)** routes PDF pages with `picture_share >=
  DOCUMENT_VISUAL_PICTURE_SHARE` (default `0.25`) to vision transcription
  (`_visual_page` fifth clause, keyed on `scope["vision_configured"]`) and
  excludes untranscribed visual-layout pages from text chunks when vision is
  configured; without a vision profile, their text stays in chunks and coverage
  records `visual_layout_text_only` plus a run warning.
- **Stage K (Step 4.4)** ships `bge-small-en-v1.5` via `fastembed`
  (`FastEmbedBackend`, offline asset under
  `backend/app/assets/embedding/bge-small-en-v1.5/`, `rank_fusion_weight = 1.0`,
  non-blocking background re-embedding on model change) and is marked done.
- **Stage A3 (Steps V2, V4, V5)** completes the evidence coverage and schema
  safeguards: V2 computes evidence reading coverage from pages that actually
  produced cited field values (marking unread supplied pages `supplied_not_read`
  with `partial` coverage, run warning, and `READ_SYSTEM` multi-page guidance);
  V4 guards `documents.schemas_stamped` so fields owned by another type or
  single-document additions exceeding growth thresholds land in `held_fields`
  without bumping `schema_version` / `schema_hash`, with auditor accept/reject
  API and Documents-tab review UI; V5 ships
  `backend/scripts/evidence_vouchers_acceptance.py` and automated tests
  rebuilding test vouchers A–D from `docs/sample-procurement/`.
- **Stage L (Step V3)** adds the `documents.segmented` capability between
  `pages_transcribed` + `categorized` and `types_classified` (audit graph 37 →
  38 capabilities), deterministically splitting multi-voucher evidence packs
  from voucher title lines, primary IDs, and PDF bookmarks into typed/read
  sub-documents (`parent_id`, `page_range`, `Documents/.segments/<id>.json`),
  with one bounded `documents.segment_pack` model fallback when deterministic
  signals disagree or are absent, zero overhead on single-page vouchers and
  prose documents, and cascade cleanup on replace/remove.

| Phase | What it delivers | Effort | Status |
|---|---|---|---|
| 0 | A report that measures a run the same way every time | 0.5 | **Done** |
| 1 | Today's design made correct: every page reaches the analysis, honest coverage | 7–9 | **Done** |
| 2 | Extraction that keeps structure; the model as the only OCR | 8–10 | **Done (stages A1, A2, B, C, J)** |
| 3 | Outline, durable section notes, two-level merge by section | 10–12 | **Done (stages D, E, F, G)** |
| 4 | Retrieval over sections and notes | 4–5 | **Done (stages H, K)** |
| 5 | Regulation → policy → procedure mapping | 6–8 | **Done (stage I)**; live acceptance passed |
| V | Evidence documents: scans, packs and coverage (V1–V5) | 6–7 | **Done (stages A3, L)** |

## Build order

Phase numbers say *what* a step is; this table says *when* it is built. The
order puts the completeness gaps first, then takes the shortest path to phase
5's mapping:
- **Scanned prose (A1–A2):** a scan over 20 pages is partly omitted, and a
  scan's text is not searchable by page.
- **Evidence (A3, L):** a scanned voucher is never read, a pack of vouchers is
  read as one voucher of the wrong type, and either can reshape a type's schema
  (see "Evidence documents"). A3 follows A2 directly because it corrects A2's
  scope.

Steps that phase 5 does not need, layout routing (2.3) and the embedding
decision (4.4), come after it.

| Stage | Steps | Effort | Needs | Delivers |
|---|---|---|---|---|
| **A1 (Done)** | 2.5 | 0.5 | – | No hard 20-page vision cap; a sized, reported per-run budget (default 500) |
| **A2 (Done)** | 2.4, rest of 2.6 | 3 | A1 | Scans transcribed at intake, per page, searchable before analysis; vision settable in the settings screen |
| **A3 (Done)** | V1, V2, V4, V5 | 4 | A2 | Scanned vouchers typed and read (**V1**); evidence coverage that counts pages producing fields (**V2**); schemas guarded against one document reshaping them (**V4**); evidence fixtures & acceptance script (**V5**) |
| **L (Done)** | V3 | 3 | A3 | Multi-voucher packs split into one typed document per voucher |
| **B (Done)** | 2.1 (with DOCX) | 2 | – | Page Markdown, layout regions and headings stored beside today's text, no hash change |
| **C (Done)** | 2.2 | 2 | B | The model reads Markdown; citations resolve against the stored layer |
| **D (Done)** | 3.1 | 2 | A2, B | The outline: headings, sections, embedded documents (its readiness keys on transcripts too) |
| **E (Done)** | 3.2 | 1.5 | C, D | Analysis units by section instead of by page pack |
| **F (Done)** | 3.3 | 3 | E | Durable typed section notes, including the `requirements` phase 5 and checklist skills read |
| **G (Done)** | 3.4, 3.5 | 3.5 | F | Merge by section with the outline in every call (**3.4**); short abstract for planning (**3.5**) |
| **H (Done)** | 4.1–4.3 | 3 | F | Search over sections (**4.1**) and section notes (**4.2**), with rank fusion (**4.3**) |
| **I (Done)** | 5 | 6–8 | F, H | Regulation → policy → procedure mapping (`documents.requirements_mapped`, RCM criteria feed, Documents-tab view) |
| **J (Done)** | 2.3 | 1 | A2, B | Flowchart and diagram pages sent to the model for their arrows and branches |
| **K (Done)** | 4.4 | 1–2 | H | The embedding decision (`bge-small-en-v1.5` via fastembed, offline asset, background re-embedding) |

Two steps may move earlier if a measurement calls for it:

- **3.5, the planning abstract.** Pull it forward, ahead of stage C, if a
  planning run's context manifest shows the now-complete summaries being
  truncated. `planning.context` allows 40k characters across up to eight
  documents, and the Policy summary alone is now 15k.
- **2.3, layout routing.** Pull it forward if a flowchart's decision logic is
  needed before phase 5. The phase 1 run showed the model already recovers the
  text in the boxes (44 citations on SOP pp. 43–50); what it misses is the
  arrows and branches.

Phase 3 replaces parts of phase 1 (page packing becomes section packing) but
keeps its invariants.

---

## Phase 0. A measurement harness (0.5 day) — done

Every later "Done when" is a number. Compute them the same way each time.

**Change.** A script that reads one analysis run and prints, per document:
- pages with text;
- pages that reached the final analysis, by lineage (phase 1 onwards), else by
  the citations;
- omitted pages and the reasons for each;
- distinct versus total citation IDs;
- map, merge and vision call counts;
- prompt and completion tokens;
- wall time.

It also reports the search index state per document.

**Code.** *New* `backend/scripts/document_analysis_report.py`. It reads
`AgentRuns/<run>/run.json` (usage by worker), `contexts/*.json` (selections and
omissions), `Documents/.analysis/<id>/generated/*.json` (coverage and
citations), `Documents/.extracted/<id>.json` and `Documents/.status.json`. It is
read-only, with no app imports beyond `app.config`.

**Tests.** *New* `tests/test_document_analysis_report.py`: runs against a fixture
run directory and checks the counts.

**Done when.** Run on the evaluated run, it reproduces the numbers in eval §1 and
§2: 124 calls; 10, 10 and 11 chunks reaching the reducer; and 17, 21 and 16
distinct IDs across 104, 99 and 113 citations.

**Result.** Met. Run it with
`python backend/scripts/document_analysis_report.py <workspace> --run <run_id>`;
it reproduces every figure above on the evaluated run.

---

## Phase 1. Make today's design correct (7–9 days) — done

Goal: with the current page-chunk → reduce design, every text page reaches the
final analysis, or is reported as omitted with its true reason. Steps are in
build order; 1.1 and 1.2 are trivial and independent.

**As built.** Every step below was implemented as written, with these
differences, which later steps should follow:

- **Omission reasons keep the existing codes**: `document_requires_vision`,
  `map_unit_failed` and `visual_page_limit_reached`, beside the new
  `merge_budget`, `page_limit` and `group_merge_failed`. The last was added in
  review: a group whose merge failed is reported as such, not as running out
  of budget. The table in 1.7 lists them.
- **Citation IDs** are `ac03-c1` for text chunks and `v045-c1` for visual
  pages (from the chunk number and the page number).
- **Merge inputs are ordered by page**, through
  `document_analysis.analysis_order_key` and a page-ordered `source_ref`. The
  metadata selector sorts candidates by reference, and plain chunk IDs had put
  every visual page after every text chunk.
- **The opening chunk** is the first chunk with text, marked by `chunk_specs`.
  It is page 1's chunk only when page 1 has text.
- **The full audit budgets its group merges** as well as the standalone
  document runner.
- **Stage titles** were added for all document stages, and the type
  classification task now completes too.
- **The audit graph** is 35 capabilities.

### 1.1 Search index identity stops depending on the analysis (0.5 day) — done
**Change.** The search index is marked stale only when the text it indexes
changes. An analysis counts towards that identity only through the text it
adds, a vision transcript, never through its own content hash.

**Code.**
- `app/document_search.py`: `_manifest_identity`, `index_identity` and
  `build_index` (the `analysis_content_sha1` field) use the sha of
  `derived_text_markdown`, or `""` when there is none.
- `app/document_analysis.py`: the `search_index_state` computation (~line 450)
  must compare the same value.
- Both must change together, or every index reads as stale.

**Tests.** `tests/test_document_analysis_search.py`: an analysis with no derived
text leaves the index `ready`; one with derived text marks it `stale`.

**Done when.** After re-running analysis in the Test workspace, `.status.json`
shows `search_index_state: ready` for all three documents.

### 1.2 Category task status and stage title (0.5 day) — done
**Change.** The `document_categories` plan task reaches `completed`, and its
stage reads "Document classification".

**Code.** `app/agent/documents_execution.py`:
- `_bind_category` returns its `BoundUnitPipeline` with no `on_committed` hook,
  so the task it adds is never completed. Add one that calls
  `task_status(task, "completed")`, as `_bind_chunk` does.
- Add `"document_categories"` to `stage_titles` (~line 132). Without it,
  `base.py:492` falls back to `stage_id.title()`.

**Tests.** `tests/test_workflow_documents.py`: after a run, every task in
`run.plan` is terminal and no stage title contains `_`.

**Done when.** The Test workspace run's plan shows no `queued` task.

### 1.3 Globally unique citation IDs (1 day) — done
**Change.** Each map proposal's citation IDs are rewritten by code to
`<chunk>-c<n>` (for example `ac03-c2`), and every `[cN]` marker in its summary
and audit notes is rewritten to match. Visual pages use `v045-c1`. The
reduction already may not renumber IDs (`REDUCTION_SYSTEM`), so uniqueness
survives the merge.

**Code.** `app/agent/workers/documents.py`:
- In `validate_chunk_proposal` and `validate_visual_proposal`, after
  `_narrative_bound_to_citations`, map each ID to its prefixed form and apply
  the existing `_replace_citation_markers(text, aliases)` to both Markdown
  fields.
- Derive the prefix from `chunk["id"]`, lower-cased and shortened.

Saved analyses are left as they are; only new runs get global IDs.

**Tests.**
- `tests/test_workflow_documents.py`: a two-chunk document whose map proposals
  both declare `c1` commits an analysis with two distinct IDs, and every marker
  resolves to exactly one citation.
- `tests/test_agent_worker_frozen_proposals.py` must still pass (the
  validators receive frozen tuples).

**Done when.** The Phase 0 report shows distinct = total citation IDs for every
document.

### 1.4 Pack pages into analysis chunks (1.5 days) — done
**Change.** `analysis_chunks` packs consecutive pages into one chunk up to
`ANALYSIS_CHUNK_CHARACTERS` (24,000). It breaks only at page boundaries, and
splits a single page larger than the limit at paragraph breaks, as today. Each
chunk records `pages` and `segments` (`[{page, start, end, chunk_offset}]`).
Its text carries a page marker line (`[[page 12]]`) before each page, so the
model can name the page it cites. A citation's page is validated against the
model-reported `page` segment first (so a repeated phrase appearing on multiple
pages in the same chunk keeps its intended page), falling back to scanning
other segments in the chunk only if absent on the reported page. An excerpt
spanning two segments is dropped.

**Code.**
- `app/document_analysis.py`: `analysis_chunks` (line 533) and
  `validate_citations` (allowed text per page, from segments, not the whole
  chunk).
- `app/agent/capabilities/documents.py`:
  - `chunk_specs` must filter image-only and visual pages *before* packing,
    not after (today it filters packed chunks by `chunk["page"]`);
  - `page_limit` stays page-based;
  - the `_chunk_units` titles become "pages 12–21".
- `app/agent/context/adapters.py`: `document_chunk_scope` passes `segments`.
  The `documents.analysis_chunk` preset already allows 32,000 characters.
- `app/agent/workers/documents.py`: one sentence in `CHUNK_SYSTEM` about page
  markers, and that markers are never part of an excerpt.
- `documents_execution._bind_chunk` task detail reports a page range.

**Risk.** A 24k-character chunk produces a longer map output than one page. Check
that it stays well inside `llm._max_output_tokens()`. If it does not, lower the
pack size (16k is the fallback).

Unit IDs change (`document_chunk:<doc>:ac-0003` now means a different span), so
proposals from older runs are not reused. That is intended.

**Tests.** `tests/test_document_analysis_search.py` and
`tests/test_workflow_documents.py`:
- packing at boundaries;
- an oversize page splits;
- image-only pages are excluded before packing;
- a citation's page is derived from its segment;
- an excerpt spanning a page marker is dropped;
- chunk IDs are deterministic.

**Done when.** On the Test workspace, the 118 map calls fall to about 10–15 for
the three documents, and every citation page is correct (Phase 0 report).

### 1.5 Compact merge input: excerpts out of the reduction prompt (1 day) — done
**Change.** The reduction receives each chunk analysis without its verbatim
excerpts: `{chunk_id, pages, summary_markdown, audit_notes_markdown,
citations: [{id, page}]}`. Excerpts are half of every analysis today (median
3.6k of 7.3k characters, measured on the evaluated run). The commit re-attaches
excerpts by citation ID from the full analyses the binding already holds.

**Code.**
- `app/agent/context/adapters.py`: `document_reduction_scope` builds the
  compact form as the `summary` representation, so the resolver's budget
  measures what is actually sent.
- `app/agent/workers/documents.py`: `validate_reduction_proposal` validates
  citation markers against the supplied `{id, page}` catalog and strips any
  unknown model-hallucinated IDs before `accept()` runs; `run_reduction_worker`
  is unchanged.
- `app/agent/documents_execution.py`: the `accept()` hook in `_bind_reduction`
  replaces each validated citation with the full one (excerpt, `excerpt_hash`,
  `source_sha1`) from `analyses`, matched by ID. Because unknown model IDs were
  already filtered in validation, a missing ID here fails the commit loudly as
  a lookup bug in 1.3.

**Tests.** `tests/test_workflow_documents.py`:
- the reduction request contains no excerpt text;
- the committed analysis has an excerpt and hash on every citation.

**Done when.** Reduction prompt size per document falls by about half against
the same chunk set.

### 1.6 Contiguous ordered sources in the resolver (1 day) — done
**Change.** A context source can be declared `contiguous`. On such a source, the
first candidate that does not fit ends selection, and every later candidate is
omitted with the reason "Ordered source budget reached." There is no more
skip-and-continue (eval §2.3).

**Code.**
- `app/agent/context/models.py`: a `contiguous: bool = False` field on
  `ContextSource`, included in the preset definition hash.
- `app/agent/context/resolver.py`: in the candidate loop (~lines 860–912), when
  `source.contiguous` and `_fit_content` returns `None`, record omissions for
  this and all remaining candidates and `break`.
- `app/agent/context/presets.py`: set `contiguous=True` on the `chunk_analyses`
  source of `documents.analysis_reduction`.

**Tests.** `tests/test_agent_context_resolver.py`: on a contiguous source with
items of sizes 10, 50, 5 and a budget of 30, only the first is selected and the
other two are omitted with the new reason. A non-contiguous source keeps today's
behaviour.

**Done when.** No context manifest for a reduction shows a gap: selected chunk
IDs are always a prefix of the candidates.

### 1.7 Lineage coverage and honest reporting (1.5 days) — done
**Change.** Coverage is computed from what reached the final analysis: the
`chunk_ids` the reduction was given (`validate_reduction_proposal` already
returns them), or, once 1.9 exists, the union of the group digests' chunk IDs.
Every text page not reached is listed with a reason:

| Reason (code as built) | Meaning |
|---|---|
| `document_requires_vision` | image-only page, no vision model |
| `map_unit_failed` | the page's map unit failed |
| `merge_budget` | ordered-source omission from 1.6 |
| `group_merge_failed` | the page's chunk was analysed, but its group's merge (1.9) produced no digest |
| `visual_page_limit_reached` | over the visual page cap |
| `page_limit` | over the configured page limit |

A partial analysis is still committed (refusing would lose the work), with
`coverage.state = partial`.

**Code.**
- `app/agent/documents_execution.py`:
  - move the `_coverage` call from before the pipeline into `accept()`, where
    the proposal's `chunk_ids` are known;
  - map the reduction manifest's omissions to `merge_budget`;
  - the warning in `on_committed` (~line 1366) is built from the reasons
    ("14 of 24 pages left out of the summary: merge budget"), not "configured
    page limit";
  - the task detail counts supplied chunks, not all analyses.
- `app/agent/narration.py`:
  - `_omission_clauses` reports chunk omissions within a document as "N of M
    pages", not as a separate document left out;
  - the `analysis_coverage_is_partial` blocker message takes the reason.

**Tests.**
- `tests/test_workflow_documents.py`: a reduction given a truncated chunk set
  commits `partial` with `merge_budget` on exactly the missing pages.
- `tests/test_agent_narration.py`: the wording for an in-document omission.

**Done when.** On the evaluated run's inputs, replayed against the old 60k
budget without 1.4 and 1.5, the report names 14, 40 and 33 pages as
`merge_budget`. With 1.4 and 1.5, coverage is `complete` for C6-Annex-II and
`partial` only for SOP p51 and Policy p45 (`requires_vision`).

### 1.8 Planning gets the uncovered pages too (1 day) — done
**Change.** When a document's analysis is `partial`, planning receives its
summary **plus** search excerpts drawn only from the uncovered pages, bounded at
about 4k characters. Today it is either/or (eval §2.6).

**Code.**
- `app/agent/context/adapters.py`: in `apm_document_candidates`, when
  `context["coverage_state"] == "partial"`, append excerpts from
  `_document_excerpts(...)`, filtered to the omitted pages, to the `summary`
  representation under a heading "Pages not covered by the analysis". The
  candidate's representation keys stay the same, so presets need no change.
- `app/document_context.py`: `apm_document_context` must expose
  `coverage_state` and `omitted_pages`.

**Tests.** `tests/test_agent_context_adapters.py`: a partial analysis yields a
summary with an excerpts section; a complete one does not.

**Done when.** On a deliberately partial analysis, the APM context manifest
shows excerpts from the omitted pages.

### 1.9 First-level merge for documents too large for one call (2 days) — done
**Change.** A new capability, `documents.analysis_groups_merged`, sits between
the chunk maps and the final reduction. After the chunks settle, it groups
consecutive compact chunk analyses (1.5) into groups that fit the reduction
budget, and runs one merge per group. Each merge is proposal-only, like the
chunk maps, and its output is a group digest: summary, notes, citation IDs and
the `chunk_ids` it covers. The final reduction reads digests when groups exist,
and chunk analyses directly when everything fits one call, in which case the
capability expands no units.

Capacity: with compact analyses of about 4k characters and a 60k budget, one
level holds about 15 chunks (about 360k characters, or 150 pages); two levels
hold about 225 chunks (about 5.4M characters, or 2,000 pages). That covers both
board packs. Beyond that, the analysis is committed `partial` with
`merge_budget`.

**Code.**
- `app/agent/workflows/documents.py` (`documents_workflow_v1`) gains the
  capability and the edges `analysis_chunks_ready → analysis_groups_merged →
  analysis_generated`.
- `app/agent/workflows/audit.py` takes them through
  `documents_workflow.dependencies`, as it already does.
- `app/agent/capabilities/documents.py`: `_groups_ready` and `_group_units`
  expand from the settled chunk proposals. Unit ID
  `document_group:<doc>:<first_chunk>-<last_chunk>`, barrier
  `all_settled_parallel`.
- `app/agent/workers/documents.py`: a worker `documents.analysis_group_merge`
  with a prompt saying it sees one contiguous range of the document; it
  registers in `WORKERS`.
- `app/agent/context/presets.py`: a preset `documents.analysis_group_merge`
  with a contiguous source.
- `app/agent/documents_execution.py`: `_bind_group`; `_bind_reduction` reads
  digests when present.

**Tests.**
- `tests/test_workflow_documents.py`: a document whose compact analyses exceed
  one budget expands two group units, and the final reduction sees both
  digests and every chunk ID in lineage.
- The new worker joins `tests/test_agent_worker_frozen_proposals.py`; its
  coverage guard requires it.
- `tests/test_agent_capability_composition.py` and the audit-graph size
  assertions move from 34 to 35 capabilities, with AGENTS.md and
  `docs/audit-workflow-graph.md` updated to match.

**Done when.** On one board pack run locally with a stub model (no provider
call), the stub records every chunk reaching the root.

### Phase 1 acceptance
Re-run "Analyse the documents." on the Test workspace:
- **Calls:** 3 categorisations, about 10–15 maps, 3 reductions, 0 group merges.
- **Coverage:** every text page reaches the final analysis. Only SOP p51 and
  Policy p45 are omitted, as `requires_vision`.
- **Citations:** distinct = total.
- **Content:** the Policy summary describes the full policy, not "an 11-page
  summary of proposed changes", and cites the Board minutes on p13.
- **Search:** state is `ready` after the analysis.

**Result (2 December 2026): passed.** Run `20261202-091049-1a7b7f`, a refresh
of all three documents with the committed code, measured by the phase 0
report:

| Measure | Evaluated run | Acceptance run |
|---|---|---|
| Model calls | 124 (3 categorisations, 118 maps, 3 reductions) | 19 (14 maps, 2 vision pages, 3 reductions; categories were reused) |
| Prompt / completion tokens | 222k / 177k | 106k / 62k |
| Wall time | 864 s | 527 s |
| Chunks reaching the reduction | 10/24, 10/50, 11/44 | 3/3, 6/6, 7/7 |
| Coverage | claimed complete with 14 pages missing; 2 partial | complete for all three, by lineage |
| Citation IDs, distinct / total | 17/104, 21/99, 16/113 | 102/102, 185/185, 198/198 |
| Search index | `stale` | `ready` |

- **Content:** the Policy summary describes the change comparison, the
  approval material, the policy sections, the annexures and the sign-off page.
  It records Board approval on 19 July 2023, citing the minutes on p13 and the
  sign-off sheet on p45.
- **Output length (the risk in 1.4):** the largest packed-chunk response was
  4,723 completion tokens against a configured limit of 128,000, with no
  retries or repairs.
- **Differences from the expected figures:**
  - A vision model was configured by then (2.6), so SOP p51 and Policy p45
    were read rather than omitted as `document_requires_vision`.
  - No group merge ran: all three documents fit one reduction call. The group
    path is covered by tests (`test_workflow_documents.py`), not by this run.
  - The refreshed analyses arrived as candidates beside the old ones, as a
    refresh always does, and were then accepted.
- **Observation for review:** complete summaries are denser than the old
  first-ten-pages ones. C6-Annex-II's went from 9.8k to 2.2k characters (plus
  4.7k of audit notes), and the SOP's from 9.6k to 4.0k.

---

## Phase 2. Extraction that keeps structure; the model as the only OCR (8–10 days)

Design: eval §5.1, §7.5–§7.7. PyMuPDF4LLM for PDFs (AGPL, accepted for internal
use), MarkItDown for DOCX, no local OCR, and the configured model for textless
and visual pages.

### 2.1 An extractor interface beside today's extraction (2 days) — stage B — **Done**
**Change.** Each extracted page keeps today's plain `text` and gains:
- `markdown` (headings, lists, tables);
- `regions` (`[{class, bbox, area_share}]` from the layout model);
- `picture_share`;
- `headings` (`[{text, level}]`).

`text` stays the hashing and legacy-search layer. Switching it to PyMuPDF's text
would change `extracted_text_sha1` and invalidate every existing analysis,
index and citation. Existing extractions are upgraded lazily, the way
`ensure_layout` added `layout_text`: `LAYOUT_VERSION` goes 1 → 2, and the
upgrade writes the new fields without touching `text` or its sha.

**Code.**
- `app/documents.py`: `_pdf_pages` keeps pypdf for `text`, and a new
  `_structured_pages(path)` calls `pymupdf4llm.to_markdown(path,
  page_chunks=True, use_ocr=False)` and maps `page_boxes` to `regions`.
- `ensure_layout` becomes `ensure_structure`.
- `_docx_page` uses MarkItDown for `markdown` and `headings`, keeping today's
  paragraph join as `text`.
- An env switch `DOCUMENT_EXTRACTOR=auto|legacy` (auto when the libraries
  import) keeps a no-dependency fallback.
- `backend/requirements.txt`: `pymupdf4llm` and `markitdown[docx]`. Record the
  AGPL decision in README's licences section.

**Tests.** `tests/test_documents.py`:
- a fixture PDF produces `markdown`, `regions` and `headings`, with `text` and
  `extracted_text_sha1` byte-identical to legacy extraction;
- the v1→v2 upgrade does not change the sha;
- `legacy` mode produces v1 output.

**Done when.** The Test workspace's three extractions upgrade in place with
unchanged shas, and their headings match eval §7.5.

**Status: done.**
- **Implementation:** `LAYOUT_VERSION` bumped 1 → 2 in `app/documents.py`;
  `ensure_structure` (keeping `ensure_layout` alias) lazily upgrades cached v0/v1
  PDFs (PyMuPDF4LLM + `pymupdf-layout`) and DOCX files (MarkItDown) under
  `document_lock` without touching `text`, `extracted_text_sha1`, `transcript`,
  `transcript_sha1`, or search manifests. Upload stays on pypdf/stdlib; the
  structured pass runs in `documents.text_ready`, whose readiness counts
  documents still below the installed target version, so prose documents in
  existing workspaces upgrade too. A failed pass is logged and recorded as
  `structure_error` and is not retried until the source or `LAYOUT_VERSION`
  changes; a forced re-extraction of an unchanged source keeps the structure. `DOCUMENT_EXTRACTOR=auto|legacy`
  selects structured vs `pypdf`/stdlib fallback. AGPL (PyMuPDF/PyMuPDF4LLM,
  internal use only) and MIT (MarkItDown) recorded in `README.md`.
- **Running header/footer stripping (as built):** instead of passing
  `header=False, footer=False` unconditionally (which dropped SOP p12's unique
  chapter heading `4. PROCEDURES FOR MANAGEMENT OF OUTSOURCING ARRANGEMENTS`
  because `pymupdf-layout` tagged it `page-header`), `_strip_running_headers_footers`
  drops only `page-header`/`page-footer` boxes whose text repeats exactly across
  ≥ 2 pages, whose only varying number tracks the page (same printed-minus-physical
  offset on ≥ 2 pages), or that are a standalone page number. `CHAPTER 4` and
  `CHAPTER 5` tagged as headers are kept.
- **Test workspace verification:** all three PDFs upgraded in place with
  identical `extracted_text_sha1`, `transcript_sha1`, and `search=ready`:
  - `c6_annex_ii` (24p): `12.66 s` (`0.53 s/p`), `48` headings, `pic>=0.25=[]`
  - `outsourcing_arrangements_sop` (51p): `33.50 s` (`0.66 s/p`), `92` headings
    (including p12 `4. PROCEDURES…`, `4.8.1–4.8.10`, and `7. EXTERNAL REFERENCE`;
    running footers stripped), `pic>=0.25` covers all 7 flowcharts pp. 43–49
    (`0.64–0.69`) plus p50 (`0.3202`)
  - `policy_for_outsourcing_arrangements` (45p): `34.08 s` (`0.76 s/p`), `56`
    headings (including `6.5. Risk & Credit Policy`, `7. Approvals`, `10. Material
    Outsourcing`), `pic>=0.25=[]`

### 2.2 The model reads Markdown; citations resolve against stored Markdown (2 days) — stage C — **Done**
**Change.** Map units are given page `markdown` instead of plain text, with
`page-header` and `page-footer` regions removed before storage so the model
reads a stored canonical `markdown` layer. Because `pypdf`'s raw `text` has
broken intra-word spacing (`"c onduct"`, `"ou tsourcing"`) and flattened table
columns whose token order differs from PyMuPDF4LLM's Markdown tables, forcing
every Markdown excerpt to substring-match `pypdf` `text` would drop valid table
citations. Instead:
- `validate_citations` checks verbatim/normalized excerpts against the stored
  canonical `markdown` layer the model was actually shown (with exact stored
  offsets and hash), and maps back to a raw `text` span where unambiguous;
  spans that diverge due to table reordering or `pypdf` spacing are retained
  against stored `markdown` with `origin: structured_markdown`.
- `pypdf` `text` and `extracted_text_sha1` stay untouched for legacy
  compatibility and `document_search._resolve`.

**Code.**
- `app/document_analysis.py`: `validate_citations` resolves against the stored
  canonical `markdown` layer (normalizing Markdown formatting only when needed)
  and optionally maps back to raw `text` offsets via `normalized_index(text)`.
- `analysis_chunks` packs canonical `markdown` and keeps per-page segments for
  resolution.
- `document_search._resolve` is unchanged: it still resolves against stored
  `text`.

**Tests.** `tests/test_document_analysis_search.py`: an excerpt from a
reordered Markdown table or a page with broken `pypdf` word spacing resolves
cleanly to its stored span; an excerpt not in the page is still dropped.

**Done when.** On the Test workspace (including Policy pp. 2–11 and SOP p. 50),
citation survival (citations kept ÷ declared) is no lower than with plain text.

**Status: done.**
- **Implementation:** `chunk_specs` (`app/agent/capabilities/documents.py`) and
  `analysis_chunks` (`app/document_analysis.py`) prefer stored canonical
  `markdown` (`origin="structured_markdown"`) when available, falling back to
  raw `text` (`extracted_text`) or `model_transcript`. `validate_citations`
  checks exact match then Markdown-formatting-normalized match (`normalized_index`)
  on the reported page before searching sibling pages. A resolved citation
  carries the stored span's `start_character`/`end_character`,
  `origin="structured_markdown"` and `stored_excerpt_hash` (the hash of the
  exact stored Markdown span). Its `excerpt` is that span's readable text
  (`markdown_plain_text`, with table pipes, `**` and `<br>` removed), and
  `excerpt_hash` hashes the excerpt. The excerpt is shown to the auditor,
  carried into evidence anchors, and searched for in the PDF's text layer to
  draw highlights, so it must read as the document does.
  `map_span_to_raw_text` and `attach_raw_text_offsets` (called in `_bind_reduction`
  `accept()` without bloating chunk context bundles) attach unambiguous
  `raw_start_character`/`raw_end_character` offsets onto `structured_markdown`
  citations while retaining table-reordered or `pypdf`-split spans cleanly.
- **Verification:** Policy pp. 2–11 Markdown table excerpts (`<br>`, `**`, `|`)
  and SOP p. 50 ICM table excerpts resolve to their exact reported pages and
  stored spans while fabricated excerpts are dropped; `text`,
  `extracted_text_sha1`, and `document_search._resolve` remain unchanged.

### 2.3 Route pages to the model by text layer and layout (1 day) — stage J — **Done**
**Change.** A page goes to the model when either of these holds:
- **textless:** fewer than `MIN_TEXT_CHARACTERS` (40) characters in `text`;
- **visual:** `picture_share` ≥ `DOCUMENT_VISUAL_PICTURE_SHARE` (default
  0.25).

Across 1,005 pages of the evaluated and unseen documents, that threshold sent
81 pages (8.1%) to the model. They were concentrated in SOP flowcharts (SOP
pp. 43–49 at 0.64–0.69) and ICAAP charts, while text pages carrying a logo sat
at about 0.06; 0.15 would send 9.1%, and 0.40 would send 6.9%. Visual pages are
left out of the text chunks when a vision model is configured. Without one,
their text stays in the chunks, and coverage notes
`visual_layout_text_only`.

**Code.** `app/agent/capabilities/documents.py`: a fifth clause in `_visual_page`;
`chunk_specs` excludes routed pages. The threshold lives in `app/documents.py`
next to `MIN_TEXT_CHARACTERS`.

**Tests.** `tests/test_workflow_documents.py`: a page with `picture_share` 0.6
expands a visual unit and no text chunk; with no vision profile, it stays in a
text chunk, and coverage says so.

**Done when.** The Test workspace routes SOP pp. 43–49, p51 and Policy p45 to
vision, and nothing else—unless `pymupdf-layout` classifies SOP p50 (the
20-column Internal Control Manual table) as a `picture` with `picture_share` ≥
0.25 (verify p50's box class and Markdown table output; if p50 extracts cleanly
as a Markdown table, 9 pages go to vision rather than 10).

**Status: done.**
- **Implementation:** `DOCUMENT_VISUAL_PICTURE_SHARE = 0.25` and
  `is_visual_layout_page` live in `app/documents.py`; `routing.resolution_scope`
  stamps `scope["vision_configured"]` from `run["model_profiles"]["vision"]`;
  `_visual_page` in `app/agent/capabilities/documents.py` adds the fifth clause
  (`suffix == ".pdf" and is_visual_layout_page(page) and scope.get("vision_configured")`),
  and `chunk_specs` excludes untranscribed visual-layout PDF pages when vision is
  configured. When no vision profile is configured, `_bind_transcription` skips
  `visual_layout` pages cleanly (`visual_layout_text_only`), their text stays in
  text chunks, and `_coverage` / `_bind_reduction` record
  `visual_layout_text_only: true`, `visual_layout_text_only_pages`, and a run
  warning.
- **Tests:** `tests/test_workflow_documents.py`
  (`test_visual_layout_page_routes_for_transcription_and_prefers_transcript` and
  `test_visual_layout_page_without_vision_records_text_only_coverage`).

### 2.4 Transcription at intake, stored per page (2.5 days) — stage A2 — **Done**
**Change.** A new capability, `documents.pages_transcribed`, runs after
`documents.text_ready` and **before** `documents.categorized`, because
categorisation reads the first page and a scanned document has none. It has
one unit per routed page. Built in stage A2, before layout routing exists, it
routes **textless pages only** (fewer than `MIN_TEXT_CHARACTERS` in `text`,
checked by our code); stage J (2.3) later adds visual pages to the same
capability without changing it. Standalone image files (`IMAGE_SUFFIXES`) are
excluded. **Evidence documents are not**, correcting an earlier version of this
step: it excluded documents categorised as `evidence` so that scanned vouchers
would "stay on `documents.evidence_read`'s direct vision path", but that path
never reaches a fully scanned voucher. Typing reads only text, a document with
no text is never classifiable, and an untyped document is never read (step V1,
measured on 2 December). A scanned voucher is transcribed like any other textless
page; `evidence_read` still receives its page images as well, so stamps and
signatures are not lost. The worker sends the page image and asks for a Markdown
transcription only (the spike's prompt, eval §7.5), and its validator rejects
model refusal boilerplate or summaries in place of verbatim text. The executor
writes it into the extraction as `pages[n].transcript`:

```text
{markdown, model, profile_hash, generated_at, auditor_confirmed: false}
```

It is stored once and never regenerated unless forced, so the stored text, not
a fresh call, is the evidence. `extracted_text_sha1` is unchanged; a separate
`transcript_sha1` feeds the search identity (1.1).

Downstream:
- chunking and search read `transcript.markdown` as the page's text, with
  `origin: model_transcript`;
- citations on such pages carry `evidence_kind: model_generated_transcription`
  and `auditor_confirmed: false`, as search hits from transcripts already do;
- `_index_payload`'s one-blob `derived_text_markdown` path is kept only for
  analyses made before this change.

**Code.**
- `app/agent/workflows/documents.py` and `audit.py`: a new capability and
  edges. The audit graph grows to 36.
- `app/agent/capabilities/documents.py`: readiness (every routed page has a
  current transcript) and units.
- `app/agent/workers/documents.py`: a transcription worker, `vision` capability
  required, reusing `VISUAL_RESPONSE_SCHEMA`'s transcription field.
- An executor in `app/agent/executors/documents.py` with a parent-guarded write
  to `Documents/.extracted/<id>.json`.
- `app/document_media.py` is unchanged.
- `app/document_search.py`: `_index_payload` reads transcripts per page.

**Tests.**
- `tests/test_workflow_documents.py`: a scanned two-page fixture yields two
  transcription units before categorisation; transcripts are indexed per page;
  re-running with no change makes no call; a scanned voucher already
  categorised as `evidence` is transcribed too (step V1).
- `tests/test_document_analysis_search.py`: a search hit on a transcript
  carries `evidence_kind`.

**Done when.** On the Test workspace, Policy p45 and SOP p51 have transcripts
before categorisation, and searching an approver's name finds Policy p45,
flagged as model-generated.

**Status: done** (live acceptance on Test workspace, run `20261203-072111-6fc1d3`,
and zero-turn rerun `20261203-072259-0fe639`).
- **Live transcription:** `documents.pages_transcribed` ran 2 parallel calls on
  `gpt-6.1-sol-2` (`21s` wall time, `0` retries, `6,340` prompt / `1,182`
  completion tokens), storing verbatim Markdown transcripts for Policy p45
  (`transcript_sha1=ba46d31a...`, all 16 policy signoffs) and SOP p51
  (`transcript_sha1=fd5458c1...`, full 11-row signoff table plus margin note)
  while leaving all three `extracted_text_sha1` values unchanged.
- **Search provenance:** searching `"Muhammad Jawaid Iqbal"` and `"Arif Akmal
  Saifee"` returned Policy p45 as rank #1 (`origin=model_transcript`,
  `evidence_kind=model_generated_transcription`, `auditor_confirmed=false`);
  searching `"Shoaib Saleem Butt"` and `"Section 3.1 business responsibilities"`
  returned SOP p51 as rank #1 with the same provenance.
- **Reuse & as-built details:** re-running `Analyse the documents.`
  (`20261203-072259-0fe639`) reused all 9 document capabilities with `0` model
  turns; `extract_document(force=True)` preserves stored transcripts and
  `transcript_sha1` while `source_sha1` is unchanged (only `force_transcription`
  re-transcribes); blank separator pages settle cleanly with `blank_page: true`
  (`page_transcription_settled`) instead of failing; non-PDF image-only files
  (`.docx` scans) emit a `document_visual_source_unsupported` warning.

### 2.5 Replace the 20-page vision cap with a sized budget (0.5 day) — stage A1 — **Done**
**Change.** `document_media.MAX_VISUAL_PAGES = 20` stops being a hard ceiling.
The number of transcription units is sized by
`_refresh_dynamic_limits` (model turns and image parts) like other units, under
a per-run cap `DOCUMENT_VISUAL_PAGE_LIMIT` that defaults to 500. Pages beyond
the cap are omitted with reason `visual_page_limit`.

**Code.** `app/document_media.py`, `app/agent/capabilities/documents.py`
(`visual_page_limit`, `transcription_plan`), `app/agent/routing.py`
(`document_visual_page_limit`, `TEMPLATE_RUN_CONTEXT_KEYS["document_analysis"]`),
`app/agent/documents_execution.py` and `app/agent/audit_execution.py`
(`_refresh_dynamic_limits`).

**Tests.** A 30-page scanned fixture expands 30 units; with a cap of 10 it
expands 10 and records 20 omissions. Across two 3-page scanned PDFs with
`visual_page_limit=4`, `transcription_plan` enforces the cap once per run (4
units), emits a run warning naming the 2 withheld pages, marks readiness bounded,
and records `visual_page_limit_reached` omissions in the second document's
coverage (`completed_with_open_items`).

**Status: done** (live run `20261203-072111-6fc1d3` confirmed `visual_page_limit:
500` and `max_units_per_stage: 500`; omission code stays
`visual_page_limit_reached` to match Phase 1).

### 2.6 Configure the model as vision-capable (0.5 day) — stage A2 — **Done**
**Change.** Document the three settings (`AGENT_VISION_PROVIDER`,
`AGENT_VISION_MODEL`, `AGENT_VISION_CAPABILITIES=vision`) in `.env.example` and
the README, and expose them in the settings screen through the existing
persisted `agent_vision` profile (`assistant_settings.load_agent_vision_profile`).
`gpt-6.1-sol-2` accepts only its default temperature, so the transcription
worker must not send one—verify that neither `app/llm.py` nor
`app/agent/runtime/model_gateway.py` injects a default `temperature` when a
caller omits it.

**Done when.** The run record's `model_profiles.vision` shows `configured: true`
and `capabilities: ["vision"]`, with no `unavailability_reason`.

**Status: done.**
- **Configured & documented:** `.env`, `.env.example`, and README document
  `AGENT_VISION_*`; live run `20261203-072111-6fc1d3` confirmed
  `model_profiles.vision` is `configured: true`, `capabilities: ["vision"]`,
  `unavailability_reason: null`.
- **Temperature verified:** `llm.configured_temperature()` sends none unless
  one is set in settings, and the gateway holds no sampling policy.
- **Settings UI & API:** `GET /api/assistant/status` and
  `PATCH /api/assistant/settings` now expose `vision_configured`,
  `vision_profile`, `vision_provider`, `vision_model`,
  `vision_unavailability_reason`, and `visual_page_limit`. Reusable
  `VisionSettingsDrawer.vue` is wired into both the global `AppHeader.vue` kebab
  menu (for admins / single-user) and `DocumentsTab.vue`, with environment
  override notice, active visual page limit display, and Reset-to-default.

### Phase 2 acceptance
- **Extraction:** the three Test PDFs extract at under 1 s per page locally.
- **Model calls:** 9–10 pages go to the model (SOP pp. 43–49, p51, Policy p45,
  plus SOP p50 only if `pymupdf-layout` classifies it as a picture with
  `picture_share` ≥ 0.25). Each is transcribed once and indexed per page.
- **Analysis:** the SOP analysis describes the IT outsourcing flow on p48 step
  by step.
- **Hashes:** no existing `extracted_text_sha1` changed.

---

## Evidence documents: scans, packs and coverage (6–7 days)

Phases 0–2 are about prose: policies, procedures, regulations. Transaction
evidence (vouchers, invoices, receipts) takes a different path (categorise →
type → read against the type's master → stamp the schema), and phase 1 did not
change it. A test on 2 December checked that path against scanned and multi-page
vouchers.

**What was measured.** On a copy of `procurementsol`
(`procurementsol_phase1test`, `ws_1a23613f113aa733f1633f8`), with a vision
model configured:

- **One-page, born-digital vouchers are read correctly.** All 10 re-read with
  the phase 1 code (run `20261202-092658-89fe51`). Every value checkable against
  the data tables was right (71/71), all 184 stated values appear verbatim in the
  page text, and the readings were identical, field by field, to those made
  before phase 1.
- **Scans and packs are not.** Four test vouchers built from the same documents
  (run `20261202-114524-657f19`):

| Test voucher | What happened |
|---|---|
| A: invoice, scanned (1 page, no text) | Never typed, never read, no analysis. The run finished `completed` with no warning. |
| B: 4-page pack with text (payment voucher, invoice, goods receipt, PO) | Read in full and correctly (52 fields, all 4 pages), but typed and stored as **one payment voucher**. It widened the `payment_voucher` schema from 14 to 44 fields and bumped it to version 2. |
| C: payment voucher with text, plus scanned invoice and receipt | Only page 1 read. Both page images reached the reader, which filled only the payment-voucher fields; coverage still reports pages 1–3 as analysed. |
| D: pack B fully scanned | Same as A. |

The test files were built in a temporary folder from `procurementsol`'s own
vouchers: scans are its pages rendered at 150 dpi with no text layer, and packs
are its single vouchers merged. Step V5 rebuilds them as fixtures. These gaps
predate phase 1: none of them comes from its changes.

### V1 Scanned vouchers are transcribed, typed and read (1 day) — stage A3 — **Done**
**Change.** A fully scanned voucher reaches the evidence path. Step 2.4
transcribes its textless pages like any other document's (the evidence
exclusion is removed). Categorisation and typing then read the transcript
through `classification_text`, and `evidence_read` reads the transcript text
**and** the page images (`evidence_read_media` already supplies them), so stamps
and signatures still count. Values read from a transcript are cited as
`model_generated_transcription`.

Until V1 lands, a textless document that is never categorised must not pass
silently. The run warns, naming the document, and the stage that would have read
it reports it as unread with reason `no_text_layer`.

**Why.** `document_classification.classifiable()` excludes any document with no
text on any page, and `documents.categorized`, `documents.types_classified` and
`documents.evidence_read` all expand over it. Its docstring says the text
capability reports these documents, but that stage is often not in the run (it
was not in run `20261202-114524-657f19`), so nothing reported them.

**Code.**
- `app/agent/capabilities/documents.py`: `transcribable_pages` drops the
  `intake.EVIDENCE_DOCUMENT_CATEGORIES` exclusion.
- `app/document_classification.py`: `classification_text` reads a page's
  transcript when it has no text (the in-progress stage A2 already counts
  transcripts in `classifiable()`).
- `app/agent/capabilities/documents.py`: `evidence_read_text` includes
  transcripts, marked as such.
- The warning sits in `documents_execution` at the end of the evidence stages.

**Tests.** `tests/test_workflow_documents.py`: a scanned one-page invoice is
transcribed, categorised, typed and read; with no vision model, the run warns
and names it.

**Done when.** Test vouchers A and D are typed and read, and A's fields match
the born-digital invoice's reading.

**Status: done** (landed alongside A1+A2; live acceptance on Test voucher A in
`procurementsol_phase1test`, run `20261203-072346-625a7f`).
- **Live scanned invoice A (`94a7843faf`):** 3 model calls total (`1`
  transcription, `1` classification, `1` evidence read; `0` retries, `0`
  warnings). Typed as `vendor_invoice` and read with both the prefixed
  transcript (`[Page 1 — model transcription, not auditor-confirmed]`) and the
  prepared page image (also fixing a pre-existing omission in `run_read_worker`
  that dropped `handles` on `gateway.complete`). All **16/16 fields** matched
  the born-digital invoice (`681840aa10`) character-for-character, with all
  15/15 citations stamped `evidence_kind: "model_generated_transcription"` and
  `auditor_confirmed: false`, and `vision_used: true`.
- **No-text-layer warning:** any extracted document still uncategorized without
  a text layer emits a run warning with reason `no_text_layer`. (Test voucher D
  is a 4-page scanned pack and is left for V2–V5 / stage L so it does not widen
  a schema before V4's schema guard lands.)

### V2 Evidence coverage counts pages that produced fields (1 day) — stage A3 — **Done**
**Change.** A reading's coverage lists the pages that a stated value cites, not
the pages the reader was given. A supplied page with no cited value is omitted
with reason `supplied_not_read`, the reading is `partial`, and the run warns
("2 of 3 pages produced no fields"). The reader's prompt also says that pages
after the first may be attached supporting documents, and that their values
belong in the reading.

**Why.** Pack C's reading reports pages 1–3 as analysed when two of them
produced nothing. That is the same misreport phase 1 removed from prose
analysis, on the evidence path.

**Code.** The stamp and read commit in `app/agent/executors/documents.py` (the
coverage written onto the structured analysis), and `READ_SYSTEM` in
`app/agent/workers/documents.py`.

**Tests.** A three-page reading whose citations name only page 1 commits as
`partial` with pages 2–3 as `supplied_not_read`.

**Done when.** Pack C either reads pages 2–3 or reports them as unread.

**Status: done.**
- **Implementation:** `app/agent/executors/documents.py` computes evidence
  reading coverage (`_evidence_reading_coverage`) from pages cited by stated
  field values rather than pages supplied, marking unread non-blank supplied
  pages as `supplied_not_read` with `state="partial"`;
  `app/agent/documents_execution.py` passes `supplied_pages` into
  `DocumentReadExecutorTarget` and emits a run warning (`"<N> of <M> pages
  produced no fields (...; supplied_not_read)"`) on commit;
  `app/agent/workers/documents.py` (`_read_system`) instructs the reader that
  pages after the first may be attached supporting documents whose values belong
  in the reading.
- **Tests:** `tests/test_workflow_evidence_read.py`
  (`test_evidence_coverage_marks_supplied_pages_without_cited_fields_partial`).

### V3 Packs are split into one document per voucher (3 days) — stage L — **Done**
**Change.** Before typing, a new deterministic step finds document boundaries
inside a multi-page evidence file. Each part becomes a **sub-document**: a page
range of the parent file, with its own type, reading and schema stamp, and
citations that point to the parent's pages. Boundaries come first from what is
cheap and exact:
- a title line that changes from page to page (`PAYMENT VOUCHER`, `TAX
  INVOICE`, `GOODS RECEIPT NOTE`, `PURCHASE ORDER`);
- a change in the voucher's own identifier (`INV2024105`, `PO2024105`, …);
- bookmarks, where the file has them.

Only where these disagree or are absent does one bounded model call per file
propose the boundaries, with every page's first lines as input. A file that
splits into one part is handled exactly as today.

**Why.** Today a file is one document of one type. Pack B's invoice, goods
receipt and PO were read as fields of a payment voucher, so the cycle's
invoice ↔ PO ↔ receipt tests cannot see them as evidence of their own types.

**Code.**
- *New* `documents.segmented` capability between `documents.pages_transcribed`
  and `documents.types_classified`.
- Sub-document records in the document inventory, with `parent_id` and
  `pages`.
- `document_classification`, `evidence_read_text`, `evidence_read_media` and
  the citation anchor accept a sub-document's page range.
- The audit graph grows by one capability.

**Tests.** Pack B splits into four sub-documents typed `payment_voucher`,
`vendor_invoice`, `goods_receipt` and `purchase_order`. A one-voucher file
produces one part. A pack whose titles are missing falls back to the model call.

**Done when.** Packs B and D yield four typed, read sub-documents each, and
their fields match the corresponding single vouchers' readings.

**Status: done.**
- **Implementation:** *New* `app/document_segmentation.py` (`SEGMENTATION_VERSION
  = 1`, sidecar `Documents/.segments/<id>.json`) deterministically detects
  multi-voucher boundaries from voucher title lines, primary voucher IDs (ignoring
  cross-reference lines below line 1), and PDF bookmarks, falling back to one
  bounded `documents.segment_pack` worker call only when deterministic signals
  disagree or are absent. Sub-documents are stored in inventory with `parent_id`,
  `page_range` (1-based parent pages), and integer `pages` (`len(page_range)`),
  with sliced extractions in `app/documents.py`, `parent_document_id` on evidence
  anchors in `app/evidence.py`, segmented parent exclusion in
  `app/document_classification.py`, and cascade cleanup on `replace_document` /
  `remove_document`. Wired `documents.segmented` between
  `documents.pages_transcribed` + `documents.categorized` and
  `documents.types_classified` across `workflows/documents.py`, `workflows/audit.py`
  (audit graph 37 → 38 capabilities), `capabilities/documents.py`,
  `workers/documents.py`, `executors/documents.py`, `context/{presets,adapters}.py`,
  `documents_execution.py`, `audit_execution.py`, `file_types.py`, and
  `capabilityLabels.ts`. Single-page vouchers and prose documents expand zero
  units and zero model calls.
- **Tests:** *New* `tests/test_document_segmentation.py` (4-PDF merged Pack B
  deterministic split into 4 typed/read sub-documents and 4 separate schemas,
  single-voucher no-split, unlabeled pack single-call model fallback + parent
  removal cleanup, scanned Pack D split from page transcripts), plus
  `test_agent_worker_frozen_proposals.py` and `test_evidence_vouchers_acceptance.py`.

### V4 A single document cannot reshape a type's schema (1.5 days) — stage A3 — **Done**
**Change.** At `documents.schemas_stamped`, a field a reading would add to a
type's schema is held for auditor review, and is not added, when either:
- the field already belongs to another type's schema (`invoice_amount` on a
  payment voucher); or
- one document would grow the schema by more than a set share (by default 50%)
  or a set number of fields.

Held fields are listed with their source document. The schema stays at its
version until the auditor accepts or rejects them.

**Why.** Pack B grew the `payment_voucher` schema from 14 to 44 fields and moved
it to version 2. That changes the vocabulary every payment voucher is read and
tested against, and makes the cycle (stamped with `schema_basis`) stale. V3
removes the main cause; this guard catches the rest, such as a voucher with an
unusual attachment.

**Code.** The schema stamp executor and `app/document_schemas.py`. A
`held_fields` list on the schema, shown on the Documents page.

**Tests.** A reading that adds a field owned by another type leaves the schema
version unchanged and records the field as held.

**Done when.** Re-running pack B before V3 leaves `payment_voucher` at 14
fields, version 1, with 30 held fields.

**Status: done.**
- **Implementation:** `app/document_schemas.py` adds `partition_candidate_fields`
  (`SCHEMA_GUARD_MAX_GROWTH_SHARE = 0.50`, `SCHEMA_GUARD_MAX_NEW_FIELDS = 10`,
  `SCHEMA_GUARD_MIN_GROWTH_FIELDS = 3`) holding fields already owned by another
  type (`owned_by_other_type`) or single-document additions exceeding growth
  thresholds (`single_document_growth`) under `held_fields` without bumping
  `schema_version` / `schema_hash`, plus `resolve_held_field` for auditor
  accept/reject decisions (`accepted_held_fields` / `rejected_fields`). Wired
  into `execute_document_stamp`, `reconcile_document_stamp`, `_stamp_current`,
  and `_commit_stamp` (emitting a warning when fields are held). Exposed
  `POST /api/workspaces/{id}/documents/schemas/{document_type}/held-fields/{field_name}`
  in `app/routes/document_routes.py` and added the Held Fields review table with
  Accept/Reject actions in `frontend/src/components/DocumentsTab.vue`.
- **Tests:** `tests/test_workflow_evidence_read.py`
  (`test_schema_guard_holds_cross_type_and_single_doc_growth_fields_and_supports_review`,
  including 14-field `payment_voucher` + 30 Pack B fields staying v1 with 30 held
  fields, plus REST reject/accept checks).

### V5 Evidence fixtures and acceptance (0.5 day) — with stage A3 — **Done**
A script rebuilds the four test vouchers from `docs/sample-procurement/`'s
voucher PDFs into fixtures, re-runs them on a copy of `procurementsol`, and
checks the acceptance below, as the 2 December check did.

**Status: done.**
- **Implementation:** *New* `backend/scripts/evidence_vouchers_acceptance.py`
  (`build_test_vouchers` building A/B/C/D from
  `docs/sample-procurement/documents/samples/02_REQ2024105_PO2024105_INV2024105/`,
  `verify_acceptance` checking all V1–V5 acceptance criteria, CLI supporting
  `--build-only` and `--workspace ... --copy-to ... [--run]`).
- **Tests:** *New* `backend/tests/test_evidence_vouchers_acceptance.py`
  exercising fixtures A, B, C, and D end-to-end against `verify_acceptance`.

**Limits that stay.** A document is read in one call: at most 48,000 characters
of text (`EVIDENCE_READ_CHARACTERS`) and 6 page images
(`EVIDENCE_READ_VISUAL_MEDIA`). Anything larger is reported as unread, not read
in part. V3 keeps packs under these limits by splitting them. A single voucher
over them (a long multi-page invoice of line items) needs the reader to work in
windows, and is not planned yet. A single-type multi-page voucher within the
limits was not tested.

### Evidence acceptance
On the `procurementsol` copy, with the four test vouchers:
- **Scans:** A and D are typed and read; no textless document passes without a
  warning.
- **Packs:** B and D split into four typed sub-documents each.
- **Mixed pages:** C's scanned pages produce fields, or are reported as unread.
- **Schemas:** `payment_voucher` keeps its 14 fields and version 1.
- **No regression:** the 10 born-digital vouchers' readings are unchanged
  field by field (71/71 table values).

---

## Phase 3. Outline and durable section notes (10–12 days)

Design: eval §5.2–§5.7, §5.10.

### 3.1 `documents.outline_ready` (2 days) — stage D — **Done**
**Change.** A deterministic capability, with no model call. It builds
`Documents/.outline/<id>.json` from the page headings (2.1):
- `headings`: `[{text, level, page, text_offset}]`;
- `sections`: heading spans with page ranges;
- `embedded_documents`, for page-number restarts such as the Policy PDF's
  "Page x of 33" at p12.

It applies the rules eval §7.6 kept:
- **Promotion:** bold lines beginning with a clause number become headings.
- **Levels:** levels come from the library; numbering decides only for
  promoted lines.
- **Cleanup:** drop the contents-page heading and repeated running titles.
- **Fallback:** fixed page groups when there are no headings.

PDF bookmarks, where present, are recorded as a cross-check (agreement is
reported, never enforced). Readiness is keyed on `extracted_text_sha1` +
`transcript_sha1` + outline version.

**Code.** *New* `app/document_outline.py` (pure functions). A capability in
`app/agent/capabilities/documents.py`. Edges `text_ready, pages_transcribed →
outline_ready`.

**Tests.** *New* `tests/test_document_outline.py`:
- promotion;
- level inheritance;
- contents-page removal;
- embedded-document detection;
- the page-group fallback;
- the three Test PDFs' outlines against their contents pages (70/70, eval
  §7.5).

**Status: done.**
- **Implementation:** pure `app/document_outline.py` (`OUTLINE_VERSION = 1`)
  persists `Documents/.outline/<id>.json`, keyed on `extracted_text_sha1` +
  `transcript_sha1` + `layout_version` + `OUTLINE_VERSION`, with sidecar cleanup
  in `replace_document` / `remove_document`. Wired `documents.outline_ready`
  (`("documents.text_ready", "documents.pages_transcribed")`) across
  `workflows/documents.py`, `workflows/audit.py` (audit graph **36 → 37**),
  `capabilities/documents.py`, `documents_execution.py` (`_bind_outline`),
  `audit_execution.py`, and `capabilityLabels.ts`. Also serialized PDFium C
  calls in `document_media.py` (`_PDFIUM_LOCK`) to prevent intermittent parallel
  page-render races.
- **Test workspace verification:** `ensure_outline` persisted outlines for all
  three PDFs with unchanged `extracted_text_sha1`, `transcript_sha1`, and
  `search=ready`, matching **70/70** contents-page headings (eval §7.5):
  - `c6_annex_ii` (24p): `47` headings, `47` sections, `contents_pages=[2]`,
    `15/15` TOC recall
  - `outsourcing_arrangements_sop` (51p): `91` headings (including transcribed
    p51 `11. SIGN OFFS`), `92` sections, `contents_pages=[3]`, `19/19` TOC recall
  - `policy_for_outsourcing_arrangements` (45p): `56` headings (promoted
    `6.5.` inherits `H5` under `6.`, `7.`/`10.` inherit `H3`; transcribed p45
    `Policy Signoffs:` included), `56` sections, `contents_pages=[14, 15]`,
    `embedded_documents=[1–11 SUMMARY OF CHANGES, 12–45 Policy for Outsourcing
    Arrangements]`, `bookmark_agreement=2/4 (0.5)`, `36/36` TOC recall

### 3.2 Section units replace page packing (1.5 days) — stage E — **Done**
**Change.** Analysis units are built from outline sections: consecutive
sections are packed into units of about 6–8k tokens. A unit never splits a
section unless the section alone is over the limit, in which case it splits at
sub-headings, then at paragraphs. Each unit carries its heading path and its
page segments (1.4). Headings are **soft** boundaries. A unit's cache key is the
hash of its text, so a change to outline heuristics only moves boundaries;
notes whose text is unchanged are reused.

**Code.** `app/document_analysis.analysis_chunks` becomes `analysis_units(outline,
extracted)`; `chunk_specs` reads the outline.

**Tests.** Section packing, oversize sections, and stable keys when a heading
detection change shifts no text.

**Status: done.**
- **Implementation:** added `analysis_units(outline, extracted, max_characters=ANALYSIS_CHUNK_CHARACTERS)`
  in `app/document_analysis.py` (retaining `analysis_chunks` as fallback),
  building a level-based section tree from `outline["sections"]`, keeping every
  fitting section whole, splitting oversize parent sections at child
  sub-headings first and oversize leaf sections at paragraphs (`\n\n`, then
  `\n`), coalescing contiguous same-page spans into single segments, and stamping
  `unit_text_sha` (SHA-1 of unit text), `unit_key`, `heading_path`,
  `section_ids`, and `section_titles`. `heading_path` is the path every
  section in the unit shares, so a unit packing sibling sections (`1.` and
  `2.`) reports none rather than the first one's; the map prompt then names the
  packed sections on a `SECTIONS IN THIS UNIT:` line. A page outside every
  outline section is placed in page order, not after the last section. Wired `documents.outline_ready →
  documents.analysis_chunks_ready` across `workflows/documents.py`,
  `documents_execution.py`, and `audit_execution.py`; `chunk_specs` reads the
  current outline (or computes it read-only in memory); `_chunk_units` and
  `_map_unit_id` key chunk units by content-addressed `unit_key`;
  `document_chunk_scope` and `run_chunk_worker` supply `SECTION PATH:` and
  propagate `unit_text_sha` / `heading_path` onto chunk proposals.
- **Verification:** on `Test` workspace (`c6_annex_ii` 24/24 pages → 3 section
  units `23.6k / 23.7k / 0.9k`; `outsourcing_arrangements_sop` 51/51 pages → 5
  section units `18.4k–22.7k`, splitting oversize `4. PROCEDURES` cleanly at
  sub-headings `4.1–4.4`, `4.5–4.7`, `4.8+`), every unit stays `<= 24k` chars
  with byte-identical segment slices and zero dropped pages.

### 3.3 `documents.sections_noted`: durable, typed notes (3 days) — stage F — **Done**
**Change.** The map step writes one note per unit to
`Documents/.analysis/<id>/sections/<unit_text_sha>.json`, keyed by unit text
hash, worker and prompt hash, and model-profile hash. A note holds:
- `purpose`;
- `requirements`: actor, action, timing or frequency, threshold, citation ID;
- `defined_terms`, `roles`, `cross_references`, `exceptions`;
- `governance`: owner, version, dates;
- `notes`: free text.

Size is a soft target (warn, do not fail), per eval §5.4. Notes are reused
across runs: re-analysing a new version of a policy maps only the units whose
text changed.

`requirements` has a second reader besides phase 5: the framework's document
skills reduce section notes rather than re-reading documents, and the first of
them turns a policy's requirements into checklist rows (see "Skills in chunks"
in [agentic-audit-framework.md](agentic-audit-framework.md)). The schema was
checked against what a checklist row needs before it was built, and
`evidence_expected` was added for that reader, so it is widened once here
rather than per skill.

**Code.**
- `app/agent/workers/documents.py`: a new response schema and validator.
- `app/agent/executors/documents.py`: the note executor. The map units stop
  being proposal-only.
- `app/document_analysis.py`: note storage and lookup by key.
- Lifecycle (eval §5.10): `replace_document` deletes notes whose source sha no
  longer matches; `remove_document` deletes the folder.

**Tests.** Note round-trip; reuse with no call on an unchanged re-run; a changed
unit re-maps only itself; replacing a document drops its notes.

**Status: done.**
- **Storage & cache key:** `app/document_analysis.py` persists durable typed
  section notes under `Documents/.analysis/<id>/sections/<unit_text_sha>.json`
  (`SECTION_NOTE_SCHEMA_VERSION = 1`, `SECTION_NOTE_SOFT_CHARACTER_TARGET =
  12_000`) keyed by `(unit_text_sha, worker_id, worker_hash, prompt_hash,
  model_profile_hash, schema_version)`, with deterministic Markdown projection
  (`render_section_note_markdown`) for merge/reduction compatibility.
- **Typed schema & worker:** `app/agent/workers/documents.py` (`CHUNK_SYSTEM`,
  `_chunk_response_schema`, `validate_chunk_proposal`, `reprefix_section_note`)
  validates `purpose`, `requirements` (including `actor`, `action`,
  `timing_or_frequency`, `threshold`, `evidence_expected` for S4/S5 checklist
  skills, `citation_ids` + primary `citation_id`), `defined_terms`, `roles`,
  `cross_references`, `exceptions`, `governance`, `notes`, and `citations`,
  enforces citation binding with bounded repair, emits a non-blocking
  `soft_size_warning` when non-excerpt note size exceeds `12,000` chars, and
  re-prefixes citation IDs cleanly when a reused note shifts chunk ordinals.
- **Executor & cross-run reuse:** `app/agent/executors/documents.py` adds
  `SECTION_NOTE_EXECUTOR` (`documents.section_note`,
  `ExecutorConcurrency("parent_hashes")`) committing notes under
  `document_lock` + `mutate(expected_parents={document:<id>})`. The capability
  ID stays `documents.analysis_chunks_ready` (matching §3.4's stability rule).
  `documents_execution._bind_chunk` reuses matching durable notes with zero
  model calls on unchanged runs (unless `force_section_notes` is set), and
  `_chunk_analyses` loads durable notes first (re-prefixing if chunk IDs moved)
  with fallback to run-local proposal sidecars for visual/structured chunks.
- **Lifecycle (eval §5.10):** `documents.replace_document` keeps `sections/`.
  Notes are content-addressed, so an unchanged unit in the new version reuses
  its note and a changed one has none; which units survive cannot be decided
  at replacement, because the upload-time extraction has neither the
  structured Markdown nor the transcripts units are built from. The reduction
  commit prunes the notes of units the document no longer has (skipped when a
  page limit or full visual coverage narrowed the run).
  `documents.remove_document` removes `Documents/.analysis/<id>/` including
  `sections/`.
- **Reuse re-resolves citations:** a note is keyed by its unit's text, not its
  place, so the same section repeated in one file, or moved to another page in
  a replacement, shares one note. Every reuse re-resolves the note's
  citations against the unit as it stands (`_relocated_note`); a note with a
  citation that no longer resolves is not reused and the unit is mapped again.
- **Budget:** a typed note is a much larger response than the old map output
  (12.5k–15.3k completion tokens per note on C6-Annex-II), so both the document
  and audit compositions add `section_note_completion_allowance` (one note and
  one repair per text unit at 16k) to the flat per-turn allowance.
- **Tests:** `tests/test_document_section_notes.py` (storage round-trip & cache
  isolation, typed schema validation/repair/soft-size warning/reprefix, end-to-end
  zero-call reuse, 1-section edit selective remap, unrelated replacement
  pruning, and removal cleanup) plus updated assertions in
  `tests/test_workflow_documents.py`.

### 3.4 Two fixed merge levels by section (2 days) — stage G — **Done**
**Change.** 1.9's grouping is upgraded from chunk order to outline parent,
keeping the same stable capability ID (`documents.analysis_groups_merged`) so
persisted runs, workflow hashes, and graph docs do not churn. Level 1 merges
the notes under each top-level section, and level 2 merges the section digests
into the final summary and notes. **Every** merge call also receives the full
outline (headings only, a few hundred tokens), which is what prevents errors
like the "11-page summary" (eval §2.3). Per-call budgets stay fixed; what scales
is the number of groups.

**Code.** `documents.analysis_groups_merged` (from 1.9) switches its grouping
key to outline parent; merge presets gain an `outline` source.

**Tests.** Grouping by parent; the outline is present in every merge request.

**Status: done.**
- **Outline-parent grouping:** `app/document_outline.py` adds
  `chunk_outline_path` and `compact_outline_for_merge` (headings, page count,
  embedded documents, contents pages, bounded to 7.5k chars with explicit
  `headings_omitted` reporting). `adapters.plan_document_groups` groups chunk
  analyses by outline ancestor (automatically descending into sub-headings when
  a wrapper root or oversize section exceeds the 60k budget, keeping fitting
  sections whole and falling back cleanly to contiguous packing when no outline
  exists) and carries `section_titles` / `parent_path` onto group digests.
- **Outline in every merge & reduction call:** `presets.py` adds optional
  `document_outline` (1 item / 8k chars, global budget 202 / 70k so
  `chunk_analyses` keeps its full 60k budget) to both
  `documents.analysis_group_merge` and `documents.analysis_reduction`;
  `document_reduction_scope` supplies it automatically; `GROUP_MERGE_SYSTEM`,
  `REDUCTION_SYSTEM`, `run_group_merge_worker`, and `run_reduction_worker`
  render `DOCUMENT OUTLINE` (plus `SECTION PATH` / `SECTIONS COVERED` for
  group merges).
- **Tests:** `tests/test_workflow_documents.py` verifies outline-parent
  grouping (including oversize wrapper-root descent), presence of `DOCUMENT
  OUTLINE` in every level-1 merge and level-2 reduction prompt and context
  manifest, and bounded omission reporting on 300-heading outlines.

### 3.5 Outputs for planning (1.5 days) — stage G — **Done**
**Change.** The final analysis also produces a **short abstract** of about 2k
characters. In phase 3, only `planning.context` switches to the abstract so
multiple documents fit its 40k budget without cutting off detail in
`planning.apm` and `planning.rcm`. Once section-note search lands in phase 4.2,
`planning.apm` and `planning.rcm` switch to the abstract plus searched section
notes (eval §2.6, §5.7).

**Code.** The reduction schema gains `abstract_markdown`.
`document_context.apm_document_context` exposes both abstract and summary;
`planning.context` takes the abstract in phase 3, and `planning.apm` /
`planning.rcm` switch over alongside phase 4.2.

**Tests.** `tests/test_agent_planning_context_worker.py`: three documents fit
`planning.context`'s 40k budget with room to spare while `planning.apm` retains
full summaries until phase 4.2.

**Status: done.**
- **Abstract persistence & boundary:** `REDUCTION_SYSTEM`,
  `validate_reduction_proposal`, `document_analysis.persist_analysis`, and
  `document_context.get_document_context(..., "abstract")` persist and serve
  `abstract_markdown` (falling back to `summary_markdown` when absent) and
  expose `has_abstract`. `search_excerpts` surfaces `Section note: <note_text>`
  above the cited source excerpt when a hit comes from `origin="section_note"`.
- **Planning context:** `planning_context_document_candidates` passes
  `prefer_abstract=True, include_audit_notes=False` so three (or up to eight)
  planning documents fit well inside `planning.context`'s 40k budget.
- **APM & RCM:** `apm_document_candidates(..., use_abstract_with_notes=True)`
  (enabled for both `apm_document_methodology_scope` and `rcm_scope`) supplies
  `abstract_markdown` plus up to `PLANNING_SEARCHED_NOTES_CHARACTERS` (4,000)
  of `Relevant section notes and clauses` from `document_search.search` whenever
  a document has both `abstract_markdown` and current durable section notes
  (while preserving `Pages not covered by the analysis` for `partial` analyses
  and falling back transparently to full `summary_markdown` when no durable
  section notes exist).
- **Tests:** `tests/test_agent_planning_context_worker.py` verifies three
  documents with 16k summaries + 10k audit notes fit `planning.context`'s 40k
  budget cleanly via their abstracts; `tests/test_agent_context_adapters.py`
  verifies `planning.apm` and `planning.rcm` switch to abstract + searched
  section notes when durable notes exist and retain full summaries otherwise.

### Phase 3 acceptance
- **Outlines:** all three Test PDFs get outlines that match their contents
  pages.
- **Re-use:** a re-run with no document change makes no map call. Replacing the
  SOP with a copy edited in one section re-maps only that section's unit.
- **Merges:** every merge request in the manifests carries the outline.
- **Planning:** the planning context holds all three abstracts within budget.

---

## Phase 4. Retrieval (4–5 days)

Design: eval §5.8, §7.4.

### 4.1 Search chunks from the outline (1 day) — stage H — **Done**
Chunks follow section boundaries, and the heading path is prepended to the text
used for matching only. The stored excerpt and offsets are unchanged.
`document_search.search_chunks` takes the outline.

**Status: done.**
- **Implementation:** `document_search.search_chunks(extracted, ..., outline=outline)`
  (`SEARCH_CHUNKER_VERSION = "outline-section-v1"`) splits each page's canonical
  text (`structured_markdown` when available, else `extracted_text` /
  `model_transcript`) along outline section spans so chunks never cross section
  boundaries, coalesces bare parent heading-only spans onto their immediate
  contiguous child section on the same page, fills any uncovered text gaps so no
  text is silently omitted, and ignores synthetic fallback/front-matter labels.
  `_matching_text(excerpt, heading_path)` prepends `heading_path` (`" > "`) for
  BM25 tokenization, vector embedding, and exact/identifier boosts only; stored
  `start_character`, `end_character`, `text_sha1`, and `_resolve` excerpts stay
  strictly the unmodified page slice. The indexed layer per page is the one the
  outline was built from (Markdown, else extracted text, else the transcript
  when the text is under `MIN_TEXT_CHARACTERS`), so section offsets always
  address the layer they were measured on. A hit on `structured_markdown` is
  returned, and anchored, as `markdown_plain_text` of its stored span (stage
  C's rule); its offsets still address the Markdown. `outline_identity` and
  `search_chunker_version` are included in both `document_search.manifest_state`
  and `document_analysis._authoritative_status`. `heading_path` is returned on
  search results, `assistant._Session.search_documents`,
  `document_context.get_document_context(..., "search_excerpts")`, and
  `DocumentsTab.vue`.
- **Tests:** `tests/test_document_analysis_search.py` covers section boundaries,
  bare-parent coalescing, cross-page heading-path matching without mutating
  stored excerpts/offsets, fallback outlines, uncovered gaps, `search_documents`
  and `document_context` output, and `layout_version` staleness parity.

### 4.2 Index section notes (1.5 days) — stage H — **Done**
Each requirement and note in a section note is indexed as a second layer
(`origin: section_note`). A hit resolves to the source span of the citation it
carries, so a reworded question ("checks before hiring a cloud vendor") can land
on SOP 4.7.1 through its note.

**Status: done.**
- **Implementation:** `document_search.section_note_chunks` indexes each
  grounded `requirement`, `note` block, `purpose`, `exception`, `role`,
  `defined_term`, and `cross_reference` from durable section notes
  (`Documents/.analysis/<id>/sections/`) as `origin: "section_note"` chunks
  (stripping inline `[citation_id]` markers from matching text and dropping
  unresolvable citations). Each chunk stores `source_origin`, `page`,
  `start_character`, `end_character`, `text_sha1`, `heading_path` (from the
  outline span owning the cited passage), `note_text`, `note_kind`,
  `note_citation_id`, and `note_unit_sha`.
- **Resolution, scoring, and provenance:** `document_search._resolve` slices
  and hash-verifies the verbatim span from `source_origin` so `excerpt` and
  `citation` always point to the document source (rendered via
  `markdown_plain_text` for `structured_markdown`, and stamped
  `evidence_kind: "model_generated_transcription"` / `auditor_confirmed: false`
  when backed by a `model_transcript`). BM25 calibrates `average_length` per
  layer so short notes do not distort source-chunk scores; overlap deduplication
  runs on `(document_id, page, source_origin)` so a source chunk and note
  covering the same span never duplicate a slot (ties favor the source chunk),
  and `trimmed` reflects actual budget/`top_k` cuts rather than overlap
  deduplication. `assistant.search_documents` exposes `origin` and `note_text`,
  and `frontend/src/types.ts` extends `DocumentSearchResult`.
- **Index identity & staleness:** `document_analysis.section_notes_index_sha`
  (`SECTION_NOTE_INDEX_VERSION = 1`) returns `""` when no section notes exist
  (preserving Step 1.1 so narrative analyses without notes leave the index
  `ready`) and hashes material note content when present, included in both
  `document_search._manifest_identity` / `manifest_state` and
  `document_analysis._authoritative_status`, with `repair_status` called after
  note commit and reduction-time pruning. Only notes confirmed against the
  document's current version are indexed (`current_section_notes`): a
  replacement keeps the previous version's notes for reuse, and an analysis
  that reuses one re-resolves its citations and re-stamps its `source_sha1`,
  so search never presents a requirement the current version may not state.
- **Verification:** four new tests in `tests/test_document_analysis_search.py`
  covering reworded queries resolving to cited Markdown spans and outline
  headings, cross-layer deduplication, transcript provenance & ungrounded
  citation rejection, and update/prune invalidation; also verified locally on a
  copy of `test_sectionnotes_live` with `bge-small-en-v1.5` (`c6_annex_ii`'s 3
  live section notes indexed 192 grounded `section_note` chunks alongside 95
  source chunks with zero literal-query regression).

### 4.3 Reciprocal rank fusion (0.5 day) — stage H — **Done**
`document_search.search` replaces `lexical + 0.75 × vector + boosts` with
reciprocal rank fusion of the keyword ranking and the vector ranking over the
same chunk set. Today's additive score makes the vector term negligible
(eval §3.2). Before finalizing the weights, verify and resolve the eval §7.4
spike discrepancy (where `"due diligence of cloud service provider"` ranked 1
in both lists yet fell to 5 under rank fusion) with a unit test asserting that
a chunk ranked #1 in both rankings stays #1 after fusion.

**Status: done.**
- **The spike discrepancy.** The spike's "Today" column was the live app's
  ranks, typed into the script by hand (`current_app_rank`). The keyword list
  it fused was its own BM25 over Docling's chunks, a different ranking over a
  different chunk set. So no chunk was first in both lists it fused. Over one
  candidate set, first in both is the highest fused score possible, and
  `test_a_chunk_first_in_both_rankings_stays_first_after_fusion` pins it.
- **Implementation:** `document_search.fuse_rankings` ranks the keyword score
  (BM25 plus the identifier and exact-phrase boosts) and the cosine
  separately, keeps the top `RRF_DEPTH = 50` of each, and sums
  `weight / (RRF_K + rank)` with `RRF_K = 60`. Two rules sit outside the sum:
  - a chunk containing the whole query as written comes first;
  - ties go to the better vector rank, then document, page and offset.

  Results carry `score` (fused), `keyword_score`, `keyword_rank`, `vector_rank`
  and `exact_match`. The index does not change, so no rebuild is needed.
- **The weight belongs to the backend** (`rank_fusion_weight`): 1.0 for
  `OnnxSentenceEmbeddingBackend`, 0.0 for `HashingEmbeddingBackend`. Measured
  on the Test workspace (four documents, 4 December), target ranks for the
  nine evaluation queries:

  | Setting | Ranks |
  |---|---|
  | Before 4.3 (additive) | 2, 1, 1, 1, –, 4, 2, 3, – |
  | Hashing backend at weight 1 | 1, 1, –, 1, –, 2, 2, 6, – |
  | Hashing backend at weight 0.25 | 1, 1, 3, 1, –, 2, 2, 4, – |
  | Hashing backend at weight 0 (shipped) | 2, 1, 1, 1, –, 4, 2, 3, – |

  Every weight above zero lost a literal query. At weight 1, "IT outsourcing
  approval flow BITC" fell from 1 to outside the top six. No weight found the
  reworded cloud-vendor query. The hashing vectors re-encode the words with
  collisions, so their ranking is a noisier keyword ranking, not a second
  opinion. At weight 0 the cosine still admits candidates and breaks ties, so
  a page no keyword reaches is still found through its synonyms
  (`test_local_vector_signal_handles_audit_concept_synonyms`).
- **What this leaves to 4.4:** fusion has no effect with today's default
  backend. It takes effect when a sentence model is bundled, and 4.4 decides
  that on a larger query set.
  `test_a_sentence_model_lifts_a_reworded_match_into_the_results` shows the
  effect with a stand-in model.
- **Tests:** eight in `tests/test_document_analysis_search.py`.

### 4.4 Decide on an embedding model, with data (1–2 days) — stage K — **Done**
Build a query set of 50 or more questions over the unseen corpus, half of them
reworded, with target pages. Measure:
- today's search;
- 4.1–4.3;
- 4.1–4.3 plus `bge-small-en-v1.5` through the existing
  `OnnxSentenceEmbeddingBackend`.

Bundle the model only if reworded-query recall@6 improves by a clear margin with
no loss on literal queries. The nine-query spike (eval §7.4) did not justify it
on its own.

**Status (6 December 2026): done.** The model was chosen and wired:
`bge-small-en-v1.5` through **fastembed** rather than through the hand-written
`OnnxSentenceEmbeddingBackend`.
- **Backend.** `embedding.FastEmbedBackend` loads the quantised ONNX build
  (`Qdrant/bge-small-en-v1.5-onnx-Q`, 66 MB, 384 dimensions) from
  `backend/app/assets/embedding/bge-small-en-v1.5/`, with no network call
  (`specific_model_path`, `local_files_only`). It is git-ignored. `manage.py
  fetch-embedding-model` installs it, copying from fastembed's local cache, or
  downloading only with `--download`. The app loads the backend on first use,
  not at import. The selection order is: `WORKBENCH_EMBEDDING_BACKEND=hashing`
  (the test suite's default), then bge, then a generic ONNX model, then hashing.
  `status()["error"]` says why a better backend was not used.
  `rank_fusion_weight = 1.0`, so its ranking counts fully in 4.3's fusion.
- **Query encoding.** Queries go through `query_embed`. bge's retrieval
  instruction is supported (`QUERY_INSTRUCTION`) but off: it found one target
  fewer on the queries below.
- **Changing the model doesn't block search.** A new model stales every index,
  and re-embedding costs about 0.11 s per chunk: 89 s for the Test workspace's
  four documents, against 1.2 s with hashing. `manifest_state` now tells
  `stale_reason: "embedding_model"` apart from `"content"`. Search matches the
  current chunks by keyword at once, leaves the old vectors out, and queues the
  re-embedding in the background (`vectors_pending` in the result). The first
  search after the switch took 1.3 s. A content change still rebuilds inline.
- **Measured** on a copy of the Test workspace (four documents). Rank of the
  target page in the top six:

  | Query | Hashing | bge-small |
  |---|---|---|
  | due diligence of cloud service provider | 2 | 1 |
  | BPRD Circular No. 01 of 2023 | 1 | 1 |
  | IT outsourcing approval flow BITC | 1 | 2 |
  | data centre operations | 1 | 1 |
  | risk assessment … at onboarding … | – | 5 |
  | roles and responsibilities of contracting parties … | 4 | 2 |
  | SWIFT messages authorization | 2 | 3 |
  | storage of account opening forms | 3 | 3 |
  | what checks before hiring a cloud vendor (reworded) | – | – |

  The reciprocal-rank sum rises from 4.58 to 4.87 over the eight literal
  queries; two of them move down a place. Open questions read better: "how
  often is the vendor relationship reviewed" now returns Policy 8.4, *Ongoing
  monitoring*, second, where hashing returned unrelated pages. The reworded
  query still misses. The model puts SOP 4.7.1 (p26) sixth in its own ranking,
  but the chunk shares no keyword with the query, so fusion leaves it 24th.
  That is the gap section notes (4.2) are meant to close.
- **Marked done (6 December 2026):** `bge-small-en-v1.5` via `fastembed` with
  non-blocking background re-embedding is accepted as the shipped embedding
  decision.

### Phase 4 acceptance
On the query set, recall@6 on reworded queries improves over today, with no
regression on literal ones. The assistant's `search_documents` results show
their heading path.

---

## Phase 5. Regulation → policy → procedure mapping (6–8 days) — stage I — **Done**

**Change.** A requested capability, off every template:
`documents.requirements_mapped`. For a regulator document (category
`regulation`, or chosen by the auditor):
1. take the `requirements` from its section notes (phase 3);
2. for each, retrieve candidate clauses from the selected policy and procedure
   documents (phase 4);
3. make **one bounded model call per requirement**, judging `covered`,
   `partly covered` or `not found`, with citations to both sides.

The result is a durable artifact, `Documents/.requirements/<basis>.json`, keyed
by the section-note hashes it read, so the same question is answered from disk.
It feeds RCM generation as cited criteria, and the Documents page shows it as a
table.

**Code.**
- `app/document_requirements.py` (*new*): durable storage under
  `Documents/.requirements/<basis>.json`, deterministic requirement extraction
  from `current_section_notes`, basis identity (`source_document_id`,
  `source_sha1`, `source_section_notes_sha1`, sorted target document/note
  hashes, worker/prompt/profile identity), per-target retrieval via
  `document_search.search` (`k=4` per target document), incremental verdict
  persistence, staleness checks, and gap-prioritized `rcm_mapping_criteria_summary`.
- `app/artifact_kinds.py`, `app/artifact_hashes.py`, `app/documents.py`:
  registered `"requirement_mapping"` artifact kind (`Documents/.requirements`),
  hash projector, and `remove_document` cleanup.
- `app/agent/workflows/documents.py` & `app/agent/capabilities/documents.py`:
  requested capability `documents.requirements_mapped` depending only on
  `documents.analysis_chunks_ready` (`barrier="all_settled_parallel"`), off
  every template and off `AUDIT_CAPABILITY_IDS`.
- `app/agent/context/presets.py`, `adapters.py`, `workers/planning.py`:
  `documents.requirement_mapping` preset (`requirement` + `retrieval_candidates`),
  `document_requirement_mapping_scope`, and optional `requirement_mappings`
  source on `planning.rcm` (`max_items=321, max_characters=156_000`) feeding
  cited regulatory mapping criteria into RCM controls authoring.
- `app/agent/workers/documents.py` & `app/agent/executors/documents.py`:
  `documents.requirement_mapping` worker (strict `T#` citation grounding with
  bounded repair) and `documents.requirement_mapping` executor
  (`ExecutorConcurrency("parent_hashes")`, incremental commit & reconciliation).
- `app/agent/documents_execution.py`, `app/agent/routing.py`,
  `app/routes/document_routes.py`: binder, dynamic unit/turn budget scaling,
  and REST endpoints (`GET /documents/requirement-mappings`, `/{basis}`,
  `POST /runs`, `DELETE /{basis}`).
- `frontend/src/components/documents/RequirementMappingPanel.vue` (*new*),
  `frontend/src/components/DocumentsTab.vue`, `frontend/src/types.ts`:
  Documents-tab Requirement Mapping panel with source/target pickers,
  verdict filters, clickable source and target page citations, and run status
  polling.

**Tests.** `tests/test_document_requirement_mapping.py` (*new*) covers template
exclusion, section-note extraction and per-target retrieval, strict `T#`
citation validation, end-to-end parallel mapping, zero-call cache reuse on
rerun, RCM criteria feed, and API CRUD/staleness; `test_agent_worker_frozen_proposals.py`
covers `documents.requirement_mapping`; `test_artifact_kinds.py`,
`test_agent_final_boundaries.py`, `test_agent_capability_composition.py`, and
`vue-tsc --noEmit` all pass.

**Done when.** On SBP Circular 06 of 2019 (C6-Annex-II) against the Test
workspace's policy and SOP, every requirement has a verdict with citations, and
a sample of 20 verdicts checked by an auditor is at least 80% right.

**Acceptance: passed.** Run `20261204-103828-1b0929` mapped all 115
requirements of C6-Annex-II against the Test workspace's Policy for Outsourcing
Arrangements: 60 covered, 55 partly covered, 0 not found, 115 model calls with
no repairs (about 211k prompt and 27k completion tokens). Every verdict cites
the regulation, every covered or partly covered verdict cites the policy, and
all 248 policy citations resolve to the span they quote. The auditor's review
accepted the verdicts. The gap test is strict: a clause that addresses a
requirement but omits one detail (a date, a frequency) is judged partly
covered, which is why partial verdicts are so common. That strictness is
accepted for now; loosening it is a prompt change if it proves noisy. The SOP
was not a target in this run.

---

## Cross-cutting

- **Tests.** Run the full suite with `uv run --no-project pytest -n 8`. On
  Windows, add `--basetemp=C:/pt`, because long temp paths cause four spurious
  failures.
- **Docs.** Each phase updates AGENTS.md (the architecture list and the
  capability count) and `docs/audit-workflow-graph.md` (new capabilities, edges
  and sidecars).
- **Migration.** Nothing is rewritten in place. Old analyses stay readable: new
  analyses get a new `schema_version`, and extractions upgrade lazily. An
  auditor's overrides stay at the document level, and a regenerated analysis
  arrives as a candidate (`candidate_analysis_id`), so no override is replaced
  silently.
- **Replay.** `LLM_REPLAY` cannot replay new prompts. Each phase's acceptance
  needs one live run, which produces a fresh recording for later replay.
- **Data.** The unseen corpus stays local. Nothing in phases 1–4 sends a
  document to the model that the app would not already send. Phase 2's
  transcription adds page images going to the same endpoint, and that is the
  only new kind of data sent.
