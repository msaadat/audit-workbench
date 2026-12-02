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

## Status (2 December 2026)

**Phases 0 and 1 are done**, committed in `3ded4fb`, and passed their live
acceptance run on the Test workspace (run `20261202-091049-1a7b7f`; results
under "Phase 1 acceptance"). The rest of the plan is built in the small stages
below, one at a time, each shippable on its own and each with its own "done
when".

| Phase | What it delivers | Effort | Status |
|---|---|---|---|
| 0 | A report that measures a run the same way every time | 0.5 | **Done** |
| 1 | Today's design made correct: every page reaches the analysis, honest coverage | 7–9 | **Done** |
| 2 | Extraction that keeps structure; the model as the only OCR | 8–10 | 2.6 partly done (vision configured); rest planned |
| 3 | Outline, durable section notes, two-level merge by section | 10–12 | Planned |
| 4 | Retrieval over sections and notes | 4–5 | Planned |
| 5 | Regulation → policy → procedure mapping | 6–8 | Planned; the goal of the stages below |

## Build order

Phase numbers say *what* a step is; this table says *when* it is built. The
order puts the scanned-document gap first, because it is the one remaining
completeness gap (a scan over 20 pages is partly omitted, and a scan's text is
not searchable by page), then takes the shortest path to phase 5's mapping.
Steps that phase 5 does not need, layout routing (2.3) and the embedding
decision (4.4), come after it.

| Stage | Steps | Effort | Needs | Delivers |
|---|---|---|---|---|
| A1 | 2.5 | 0.5 | – | No hard 20-page vision cap; a sized, reported budget |
| A2 | 2.4, rest of 2.6 | 3 | A1 | Scans transcribed at intake, per page, searchable before analysis; vision settable in the settings screen |
| B | 2.1 (with DOCX) | 2 | – | Page Markdown, layout regions and headings stored beside today's text, no hash change |
| C | 2.2 | 2 | B | The model reads Markdown; citations resolve against the stored layer |
| D | 3.1 | 2 | A2, B | The outline: headings, sections, embedded documents (its readiness keys on transcripts too) |
| E | 3.2 | 1.5 | C, D | Analysis units by section instead of by page pack |
| F | 3.3 | 3 | E | Durable typed section notes, including the `requirements` phase 5 reads |
| G | 3.4, 3.5 | 3.5 | F | Merge by section with the outline in every call; the short abstract for planning |
| H | 4.1–4.3 | 3 | F | Search over sections and section notes, with rank fusion |
| I | 5 | 6–8 | F, H | Regulation → policy → procedure mapping |
| J | 2.3 | 1 | A2, B | Flowchart and diagram pages sent to the model for their arrows and branches |
| K | 4.4 | 1–2 | H | The embedding decision, measured, with the mapping's own queries in the set |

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

### 2.1 An extractor interface beside today's extraction (2 days) — stage B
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

### 2.2 The model reads Markdown; citations resolve against stored Markdown (2 days) — stage C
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

### 2.3 Route pages to the model by text layer and layout (1 day) — stage J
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

### 2.4 Transcription at intake, stored per page (2.5 days) — stage A2
**Change.** A new capability, `documents.pages_transcribed`, runs after
`documents.text_ready` and **before** `documents.categorized`, because
categorisation reads the first page and a scanned document has none. It has
one unit per routed page. Built in stage A2, before layout routing exists, it
routes **textless pages only** (fewer than `MIN_TEXT_CHARACTERS` in `text`,
checked by our code); stage J (2.3) later adds visual pages to the same
capability without changing it. Standalone image files (`IMAGE_SUFFIXES`) and
documents already categorized as `evidence` are excluded so scanned
transaction vouchers stay on `documents.evidence_read`'s direct vision path
instead of paying a duplicate transcription turn or losing visual cues (stamps,
signatures). The worker sends the page image and asks for a Markdown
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
  re-running with no change makes no call.
- `tests/test_document_analysis_search.py`: a search hit on a transcript
  carries `evidence_kind`.

**Done when.** On the Test workspace, Policy p45 and SOP p51 have transcripts
before categorisation, and searching an approver's name finds Policy p45,
flagged as model-generated.

### 2.5 Replace the 20-page vision cap with a sized budget (0.5 day) — stage A1
**Change.** `document_media.MAX_VISUAL_PAGES = 20` stops being a hard ceiling.
The number of transcription units is sized by
`_refresh_dynamic_limits` (model turns and image parts) like other units, under
a per-run cap `DOCUMENT_VISUAL_PAGE_LIMIT` that defaults to 500. Pages beyond
the cap are omitted with reason `visual_page_limit`.

**Code.** `app/document_media.py`, `app/agent/capabilities/documents.py`
(`visual_page_limit`), `app/agent/routing.py` (`document_visual_page_limit`),
and `app/agent/documents_execution.py` (`_refresh_dynamic_limits`).

**Tests.** A 30-page scanned fixture expands 30 units. With a cap of 10, it
expands 10 and records 20 omissions.

### 2.6 Configure the model as vision-capable (0.5 day) — partly done; rest in stage A2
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

**Status: partly done.**
- **Configured:** the three settings are set in this deployment's `.env`, and
  the phase 1 acceptance run met this step's "done when".
- **Documented:** they were already in `.env.example` and the README.
- **Temperature verified:** `llm.configured_temperature()` sends none unless
  one is set in settings, and the gateway holds no sampling policy.
- **Remaining, in stage A2:** exposing the profile in the settings screen.

### Phase 2 acceptance
- **Extraction:** the three Test PDFs extract at under 1 s per page locally.
- **Model calls:** 9–10 pages go to the model (SOP pp. 43–49, p51, Policy p45,
  plus SOP p50 only if `pymupdf-layout` classifies it as a picture with
  `picture_share` ≥ 0.25). Each is transcribed once and indexed per page.
- **Analysis:** the SOP analysis describes the IT outsourcing flow on p48 step
  by step.
- **Hashes:** no existing `extracted_text_sha1` changed.

---

## Phase 3. Outline and durable section notes (10–12 days)

Design: eval §5.2–§5.7, §5.10.

### 3.1 `documents.outline_ready` (2 days) — stage D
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

### 3.2 Section units replace page packing (1.5 days) — stage E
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

### 3.3 `documents.sections_noted`: durable, typed notes (3 days) — stage F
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

**Code.**
- `app/agent/workers/documents.py`: a new response schema and validator.
- `app/agent/executors/documents.py`: the note executor. The map units stop
  being proposal-only.
- `app/document_analysis.py`: note storage and lookup by key.
- Lifecycle (eval §5.10): `replace_document` deletes notes whose source sha no
  longer matches; `remove_document` deletes the folder.

**Tests.** Note round-trip; reuse with no call on an unchanged re-run; a changed
unit re-maps only itself; replacing a document drops its notes.

### 3.4 Two fixed merge levels by section (2 days) — stage G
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

### 3.5 Outputs for planning (1.5 days) — stage G (may move earlier)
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

### 4.1 Search chunks from the outline (1 day) — stage H
Chunks follow section boundaries, and the heading path is prepended to the text
used for matching only. The stored excerpt and offsets are unchanged.
`document_search.search_chunks` takes the outline.

### 4.2 Index section notes (1.5 days) — stage H
Each requirement and note in a section note is indexed as a second layer
(`origin: section_note`). A hit resolves to the source span of the citation it
carries, so a reworded question ("checks before hiring a cloud vendor") can land
on SOP 4.7.1 through its note.

### 4.3 Reciprocal rank fusion (0.5 day) — stage H
`document_search.search` replaces `lexical + 0.75 × vector + boosts` with
reciprocal rank fusion of the keyword ranking and the vector ranking over the
same chunk set. Today's additive score makes the vector term negligible
(eval §3.2). Before finalizing the weights, verify and resolve the eval §7.4
spike discrepancy (where `"due diligence of cloud service provider"` ranked 1
in both lists yet fell to 5 under rank fusion) with a unit test asserting that
a chunk ranked #1 in both rankings stays #1 after fusion.

### 4.4 Decide on an embedding model, with data (1–2 days) — stage K
Build a query set of 50 or more questions over the unseen corpus, half of them
reworded, with target pages. Measure:
- today's search;
- 4.1–4.3;
- 4.1–4.3 plus `bge-small-en-v1.5` through the existing
  `OnnxSentenceEmbeddingBackend`.

Bundle the model only if reworded-query recall@6 improves by a clear margin with
no loss on literal queries. The nine-query spike (eval §7.4) did not justify it
on its own.

### Phase 4 acceptance
On the query set, recall@6 on reworded queries improves over today, with no
regression on literal ones. The assistant's `search_documents` results show
their heading path.

---

## Phase 5. Regulation → policy → procedure mapping (6–8 days) — stage I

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
- A capability in `app/agent/capabilities/documents.py`.
- A worker and executor.
- A preset with `retrieval_candidates` (requirement text plus up to k excerpts
  per document).
- A Documents-tab view.

**Done when.** On SBP Circular 06 of 2019 (C6-Annex-II) against the Test
workspace's policy and SOP, every requirement has a verdict with citations, and
a sample of 20 verdicts checked by an auditor is at least 80% right.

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
