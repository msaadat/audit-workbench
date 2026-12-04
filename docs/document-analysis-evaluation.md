# Document analysis: evaluation and proposed architecture

December 2026. Evaluated against workspace **Test** (`ws_1a22ff8846a54fef1d1f37a`),
run `20261201-054519-bf474f` ("Analyse the documents."), `documents_workflow_v1`.
Revised after a second review. Every claim in that review was checked against
the workspace and the code.

**In one paragraph.** Every page that has text was extracted, analysed page by
page, and indexed for search. But each final document analysis is written from
only about the first 10 pages, because the reduction step has a fixed
60,000-character input limit and drops the rest without saying so clearly. The
coverage record still reports the whole document as covered, and on one
document the result is a summary that is plainly wrong. Every inline citation
marker in the three saved analyses is ambiguous, because citation IDs collide
across pages. Extraction itself loses table and flowchart structure. Search
reaches every page, but in practice it is keyword-only. The proposal is to treat
a long document as a tree of sections and merge it in two fixed levels of
bounded size, so every page reaches the top. Coverage would then be derived from
what actually reached the final analysis. A spike of six extraction libraries
(§7) found that the document structure should come from a library rather than
rules written here. It recommends PyMuPDF4LLM for PDFs, MarkItDown for DOCX,
and the configured model as the only OCR for textless and visual pages.

---

## 1. The run

Three policy PDFs, all categorised `policy`:

| Document | Id | Pages |
|---|---|---|
| C6-Annex-II (SBP BPRD Circular 06/2019) | `7a0bca313c` | 24 |
| Outsourcing Arrangements SOP | `b77932e5fb` | 51 |
| Policy for Outsourcing Arrangements (summary of changes + full policy, May 2023) | `e78fb19bff` | 45 |

| Measure | Value |
|---|---|
| Wall time | 14 min (05:45:20 → 05:59:44) |
| Model calls | 124: 3 categorisation, 118 page analyses (map), 3 reductions |
| Prompt / completion tokens | 221,861 / 177,237 |
| Map latency (summed) | 2,751 s at concurrency 4 (≈ 11.5 min wall) |
| Reduce latency (summed) | 153 s |
| Retries / failed units | 0 / 0 |
| Provider / model | `lmstudio` / `gpt-6.1-sol-2`, no vision profile configured |
| Final status | `completed_with_open_items` |

## 2. Were the documents completely processed?

| Document | Text extracted | Pages analysed (map) | Pages that reached the final analysis |
|---|---|---|---|
| C6-Annex-II | 24 / 24 | 24 | **1–10** (14 dropped) |
| Outsourcing SOP | 50 / 51 (p51 image only) | 50 | **1–9 and 30** (40 dropped) |
| Policy for Outsourcing | 44 / 45 (p45 image only) | 44 | **1–11** (33 dropped) |

### 2.1 Extraction: every page has text, but structure is lost
Every page with text was extracted (`Documents/.extracted/*.json`). The
image-only pages (SOP p51, Policy p45) were flagged `image_only` and left out.
Having the characters is not the same as having the content, though:

- **Tables (SOP p50, "10. Internal Control Manual").** `layout_text` holds
  215 characters (the title and footer) against 6,482 in plain `text`. The
  plain text flattens the control matrix (about 20 columns) and splits its
  header between the top and bottom of the page.
- **Flowcharts (SOP p43–49, "9. Process Flow Diagrams").** `layout_text` drops
  all seven swimlane diagrams. Plain `text` has 40–122 one-letter lines per
  page (`D\nE\nF\nE\nR\nR\nE\nD`) and no arrows or lanes. These pages have
  1,255–1,902 characters, so the image-only rule (fewer than
  `MIN_TEXT_CHARACTERS = 40` characters and an image) never fires. They would
  not be sent to vision even with a vision model configured.
- **Side-by-side comparison tables (Policy p2–11).** The "Existing" and
  "Proposed" columns come out one after the other in plain `text`, which is what
  `analysis_chunks` reads, and column boundaries are lost on rows that span
  pages.
- **DOCX** (`documents._docx_page`, not exercised by this run). The whole
  file is placed on `page: 1`, table cells become separate paragraphs, and
  heading styles (`w:pStyle`) are dropped.
- **The image-only pages carry approval evidence.** OCR in the spike (§7)
  recovered both pages:
  - **Policy p45** is the policy sign-off sheet: the executive approvers by
    name and title, followed by "Board of Directors".
  - **SOP p51** is "11. Sign offs".

  The Policy summary says approval and adoption "are not evidenced". The
  Board minutes approving the policy (243rd meeting, 19 July 2023, p13) *were*
  in the extracted text, OCR'd as "MlNUTES", but never reached the reducer
  (§2.3). The sign-off sheet was never extracted at all.

### 2.2 Map step: every text page was read
Each text page got its own model call (118 units, all succeeded). The two
image-only pages were recorded as `document_requires_vision`.

### 2.3 Reduction: not complete
The `documents.analysis_reduction` preset caps chunk analyses at 60,000
characters ([presets.py](../backend/app/agent/context/presets.py)). Each page
analysis came out at about 6,000 characters, so only about 10 fit. The context
manifests under `AgentRuns/<run>/contexts/document_analysis%3A*.json` list the
other 87 as `"Global or per-source size limit reached."`

The context resolver ([resolver.py](../backend/app/agent/context/resolver.py))
fills a source's budget in candidate order. When a candidate does not fit, it
**skips it and carries on**, trying later and smaller ones. That is sensible
packing for a ranked set of items. For a sequence in page order, it silently
creates gaps: front matter always survives, and SOP page 30 slipped in after
pages 10–29 had been skipped.

Consequences:

- **The Policy summary is factually wrong.** It says the document is "an 11-page
  Summary of Proposed Changes … rather than the complete policy". Pages 12–44
  are the complete policy, with its own "Page x of 33" numbering. They never
  reached the reducer.
- **The SOP summary is built from front matter.** The procedures on pages 10–50
  are absent: cloud due diligence (4.7.1), the IT outsourcing flow (9.6) and the
  appendices.
- **Citations stop early.** No citation in any of the three analyses goes past
  page 11, except one on SOP page 30.

### 2.4 Citation IDs collide
Every map chunk numbers its citations from `c1`, and the reduction worker may
not renumber them ([workers/documents.py](../backend/app/agent/workers/documents.py),
`validate_reduction_proposal`). The saved analyses therefore have:

| Document | Citations | Distinct IDs | Times `c1` is used |
|---|---|---|---|
| C6-Annex-II | 104 | 17 | 10 |
| Outsourcing SOP | 99 | 21 | 10 |
| Policy for Outsourcing | 113 | 16 | 11 |

So every inline `[cN]` marker in the summaries and audit notes can point to
any of up to 11 excerpts on different pages.

### 2.5 Coverage, warnings and narration misreport
- **Coverage** is computed from the map analyses, not from what the reducer
  received ([documents_execution.py](../backend/app/agent/documents_execution.py),
  `_coverage`). C6-Annex-II is recorded as `complete` with all 24 pages
  "analysed", although 14 never reached the summary.
- **Warnings** read "analyzed to its configured page limit". The only real
  reason recorded for any omission was `document_requires_vision`.
- **Narration.** The run events do mention the cut, but misleadingly.
  `narration.py` groups the omitted chunk references by document, so the run
  says "Reading 1 document … C6-Annex-II.pdf. Leaving out a policy document —
  past the size limit." That reads as if a different document was dropped,
  rather than 14 of this one's 24 pages.
- **Task detail** says "c6_annex_ii: consolidated 24 analyzed sections" when
  10 were consolidated.
- **Plan projection.** The `document_categories` task in `run.json` stayed
  `queued` after its stage succeeded, and its title is unformatted
  ("Document_Categories").

This breaks the project's own principle (AGENTS.md, §1): *a bounded sample
presented as the whole is worse than no sample.*

### 2.6 Downstream effect on planning
- `apm_document_candidates` ([adapters.py](../backend/app/agent/context/adapters.py))
  supplies either a current analysis's summary or, only when there is none,
  search excerpts. A truncated analysis therefore keeps planning from
  searching the pages it left out.
- `planning.context` allows 40,000 characters across up to eight documents. The
  three current summaries are about 15k each, so they already overflow it, and
  a more faithful analysis would overflow it further.

### 2.7 Wasted spend
About 70% of the map calls (pages 11 onward) were paid for and never reached
any summary. Their outputs survive only as run-local proposal sidecars.

### 2.8 Root causes
1. **Single-shot reduction with a fixed budget.** There is no second level of
   merging, so anything past the budget is dropped.
2. **The map step expands instead of condensing.** Median map output is about
   3.2× its input page, mostly verbatim citation excerpts inside JSON, so the
   budget fills after roughly 10 pages.
3. **One page per call.** `analysis_chunks` ([document_analysis.py](../backend/app/document_analysis.py))
   loops page by page and never packs pages together. Its 24,000-character
   `ANALYSIS_CHUNK_CHARACTERS` limit is therefore never used.
4. **The resolver skips and continues on ordered sources**, which hides gaps.
5. **Coverage ignores resolver omissions.** They are recorded in the manifest
   but never reach coverage.
6. **Citation IDs are local to each chunk**, but the merged result treats them
   as if they were global.
7. **Extraction keeps characters but not structure**, and routing to vision
   looks only at character count.

## 3. Are the documents searchable (RAG)?

Yes, with two caveats.

### 3.1 Index state
| Document | Search chunks | Text pages covered |
|---|---|---|
| C6-Annex-II | 45 | 24 / 24 |
| Outsourcing SOP | 98 | 50 / 50 |
| Policy for Outsourcing | 102 | 44 / 44 |

The status catalogue shows every index as `stale`. The index identity includes
the active analysis's `content_sha1`, and the analysis was written after the
index was built. The indexed text did not change: an analysis contributes
indexed text only when it carries a vision transcript, and none of these do.
`document_search.search` rebuilds a stale index on first use, so the label is
misleading rather than harmful. On a copy of the workspace the first query took
1.1 s, and later queries about 60 ms.

### 3.2 Retrieval quality (tested on a scratch copy)

| Query | Target | Result |
|---|---|---|
| "due diligence of cloud service provider" | SOP p25 | rank 1 |
| "BPRD Circular No. 01 of 2023" | SOP p40 | rank 1 |
| "IT outsourcing approval flow BITC" | SOP p48 | rank 1 |
| "data centre operations" | Policy p42 | rank 1 |
| "risk assessment of outsourced activities at onboarding…" | Policy p20 | rank 1 |
| "SWIFT messages authorization" | C6 p22 | rank 2 |
| "storage of account opening forms" | C6 p15 | rank 4 |
| "what checks before hiring a cloud vendor" (paraphrase of SOP p25) | SOP p25 | **not in top 6** |

Pages left out of the summaries can still be reached through search. But the
embedding backend is `local-hashing-embeddings-v1`, a hashed bag of words rather
than a semantic model. Its score is weighted 0.75 × about 0.3, against keyword
(BM25) scores of 5–20, so ranking is effectively keyword-only and reworded
questions fail. The ONNX sentence-encoder backend is supported in
`app/embedding.py` but not installed, and `onnxruntime` is not in any
requirements file.

Search excerpts come from the same extracted text, so the table and flowchart
pages in §2.1 are found as fragments rather than structure.

## 4. Design evaluation

### What works
- Every text page is extracted, with exact character offsets, and pages with
  no text are detected.
- The map step is parallel, resumable and sidecar-backed, so a crash does not
  bill the provider twice.
- Citations are bound to exact excerpts. The reduction can only carry citations
  the map step bound, so it cannot invent one.
- Search is local and hybrid, and every excerpt resolves back to exact text.

### Design problems, most serious first
1. **The reduction is single-shot with a fixed 60k budget** and drops input
   once the document is longer than about 10 pages.
2. **Citation IDs collide across chunks**, which makes every inline marker
   ambiguous.
3. **Coverage, warnings, narration and task detail misreport the cut.**
4. **Extraction loses tables and flowcharts**, and vision routing never sees
   them.
5. **Map output expands text (about 3×)**, mostly verbatim excerpts.
6. **One page per call**, whatever its length.
7. **The resolver skips and continues on ordered sources.**
8. **Planning's fallback is either/or**: a partial analysis blocks search
   excerpts, and planning budgets are already overrun.
9. **The search index is marked stale on every analysis**, even when the
   analysis contributes nothing to it.
10. **Retrieval is effectively keyword-only.**
11. **Intermediate results are run-local**, so nothing downstream can reuse
    them, and every re-run starts from scratch.

## 5. Proposed architecture

**Core idea.** Treat a long document as a tree of sections, not a list of pages:

- Work out the structure locally, once.
- Analyse units of bounded size.
- Merge in **two fixed levels** whose call size is bounded, so every unit
  reaches the top.
- Keep the intermediate layers as durable artifacts that search, planning and
  the assistant read.
- Derive coverage from lineage: the pages that actually reached the final
  analysis.

```text
text_ready ─► outline_ready ─► sections_noted ─► analysis_groups_merged ─► analysis_generated
 (exists)     (local, no model)   (map, durable)     (level 1, bounded)       (level 2, bounded)
                    │                   │
                    └──────────► search index (sections + section notes)
```

### 5.1 Extraction that keeps structure
These fixes sit in front of everything else, since no later step can recover
structure the extraction step lost. **They come from a layout library, not from
rules written here** (§7): a layout model finds headings, tables, pictures and
reading order across varied documents, which heuristics on plain text would not
do reliably.

- **One extractor interface, PyMuPDF4LLM behind it for PDFs** (§7.7). It
  returns per-page Markdown with headings, lists and tables, using its bundled
  layout model. Today's `pypdf`/`pypdfium2` text stays untouched as the fallback
  when the library is not installed and to preserve existing `extracted_text_sha1`
  hashes; when a model reads stored `markdown`, citations resolve against that
  stored `markdown` layer (see below) so table reordering or broken `pypdf`
  spacing never breaks citation verification.
  AGPL-3.0 is accepted because the workbench is used internally only. That
  decision has to be revisited if the workbench is ever distributed outside
  the organisation.
- **No local OCR. Pages without usable text go to the configured model.**
  Two kinds of page need it:
  - **Textless pages**: scans, and signed sheets like Policy p45. Fewer than
    40 characters in the text layer, checked by our code. Not the library's
    OCR decision model, which sent 44 of the SOP's 51 pages to OCR because of a
    logo.
  - **Visual pages**: flowcharts and diagrams, chosen by a layout signal and
    not by character count, since the SOP flowcharts have 1,255–1,902
    characters of scrambled text.

  The configured model beat every local OCR engine tested (§7.5). It
  transcribed scanned pages at 0.99 word recall against 0.93 for the best local
  set-up, rebuilt SOP p48's swimlanes and labelled decision branches, and read
  handwritten sign-off dates. The existing vision path does this once the model
  is declared vision-capable (`AGENT_VISION_PROVIDER`, `AGENT_VISION_MODEL`,
  `AGENT_VISION_CAPABILITIES=vision`). Dropping local OCR also keeps OpenCV,
  Shapely and the OCR models out of the install, about 180 MB.
- **The model's transcript is part of extraction, stored per page.** Today a
  vision transcript is produced only during analysis. Search then indexes it
  as one block attached to the first page it cites
  (`document_search._index_payload`). Instead, the transcript is written at
  intake into the extracted-text layer, page by page, with `origin:
  model_transcript` and `auditor_confirmed: false`. Search and citations then
  work on a scanned page before any analysis runs, and the stored transcript,
  not a fresh call, is the evidence: a model can vary between runs and can
  invent text, where OCR fails visibly. Transcription validation rejects
  refusal boilerplate or summaries in place of verbatim text. Standalone image
  files (`IMAGE_SUFFIXES`) bypass pre-categorization transcription. Scanned
  vouchers do **not**: an earlier version excluded documents categorized as
  `evidence`, to keep them on `documents.evidence_read`'s vision path, but a
  voucher with no text is never typed and so never reaches that path (measured 2
  December; implementation plan, "Evidence documents", step V1). They are
  transcribed like any other textless page, and `evidence_read` still receives
  their page images, so stamps and signatures are not lost.
- **The 20-page vision cap is lifted.** `document_media.MAX_VISUAL_PAGES = 20`
  is a hard ceiling that `DOCUMENT_VISUAL_PAGE_LIMIT` can only lower. Without
  local OCR, a 60-page scanned bundle would otherwise report 40 pages omitted.
  The cap becomes a per-run budget like the others, sized from the number of
  textless and visual pages.
- **No vision model, no fallback.** When the model is not configured or not
  reachable, textless and visual pages are recorded as omitted with that
  reason, never analysed as scrambled text. That is the cost of having no local
  OCR, accepted because the model is always configured in this deployment.
- **DOCX** goes through MarkItDown (MIT), which kept the file's 36 headings,
  their levels and its tables in 1.5 s. PyMuPDF4LLM over-detected headings in
  a DOCX and took 20 s. Each paragraph records where it sits in the heading
  structure, since a DOCX has no pages to cite.
- **Cleaned text is a stored layer.** Running headers and footers are removed
  in a stored canonical `markdown` layer (per page) rather than stripped on the
  fly. Citations produced from structured Markdown resolve against that stored
  `markdown` layer (and map back to raw `text` offsets only when they align
  cleanly), avoiding false citation drops where `pypdf` has broken intra-word
  spaces (`"c onduct"`, `"ou tsourcing"`) or flattened table columns.
  `document_search._resolve` keeps resolving against stored text.

### 5.2 `documents.outline_ready` (new, deterministic, no model call)
The headings come from the extraction library (§5.1). On 20 unseen
regulatory and bank documents, PyMuPDF4LLM alone found 91% of contents-page
entries (§7.6). This stage's own work is small:

1. **Promotion.** A bold line, or a bold list item, that starts with a clause
   number (`4.`, `6.5.`, `XI.`) is a heading. On unseen documents this added
   1.6 points of recall, and about one false heading in twenty documents
   (§7.6). It is cheap, but it is a small correction, not the source of the
   structure.
2. **Levels.** Levels come from the library, not from the numbering. Deriving
   levels from numbering was tuned on the first three files and did not
   generalise: against author bookmarks it got parent/child order right in 25
   of 35 pairs, where the library's own levels got 32. Numbering decides the
   level only for promoted lines, and for a library that returns flat levels,
   as Docling does. PDF bookmarks and the contents page, where present, are
   cross-checks, not the source.
3. **Cleanup.** Drop the "Table of Contents" heading and running titles that
   repeat on every page.
4. **Fallback.** When the library is unavailable or finds no headings, use
   fixed page groups.

It also detects a second document inside the file. The Policy PDF is a change
summary followed by the full policy, which restarts its own "Page x of 33"
numbering at page 12.

Detected headings are **soft packing boundaries**, not cache keys. A change
to the detection heuristics must not invalidate cached section notes.

### 5.3 Analysis units
Sections are grouped into units of about 6–8k tokens. Units do not split a
clause where that can be avoided, and each carries its heading path. A unit's
cache key is the hash of its text, not its section ID. For the three documents
evaluated (about 55k tokens of text), this gives roughly 10–12 map calls
instead of 118.

No library tested does this packing. Docling's `HybridChunker`, even at a
6,000-token limit, produced 45, 71 and 54 chunks for the three PDFs, because it
merges only peers under the same heading (§7.4). Packing sections into
analysis units is a small step of our own, and so is building search chunks
from the outline with their heading path.

### 5.4 `documents.sections_noted` (map, durable)
One structured note per unit:

- the section's purpose;
- requirements and obligations (actor, action, timing or frequency, threshold),
  each with a citation;
- defined terms, roles, cross-references and exceptions;
- governance metadata (owner, version, dates);
- a short free-text field for anything the types miss.

**Citation IDs are global and deterministic**, for example `p04-c1`
(page-local) or `u03-c1` (unit-local), assigned by code before any merge.

**Excerpts stay out of merge prompts.** The note keeps its verbatim excerpts in
its own sidecar. Merge levels see only citation IDs and page numbers, and the
commit re-attaches the verbatim excerpts from the leaf sidecars. This removes
most of the current 3× expansion without forcing the model to drop
requirements.

The size of a note has a **soft target** (warn, do not fail). A hard cap on
dense regulatory text, which can carry 20 or more numbered clauses a page,
would either cause repeated validation failures or force the model to drop
concrete requirements.

Notes are stored under `Documents/.analysis/<id>/sections/`, keyed by
(unit text hash, worker and prompt hash, model-profile hash).

### 5.5 Merging in two fixed levels
`WorkflowRunner` expands a stage's units at the start of the stage, so the
merge is two declared capabilities rather than levels added at run time:

- **`documents.analysis_groups_merged`** (level 1). This stage expands after
  the notes exist, when their sizes are known. In phase 1 it groups consecutive
  chunks; in phase 3 it groups notes by outline parent, into groups that fit a
  **fixed per-call budget** declared in a static preset. Keeping one stable
  capability ID avoids workflow-hash churn across phases. A document whose notes
  fit one call expands no level-1 units.
- **`documents.analysis_generated`** (level 2). It merges the group digests into
  the final summary and audit notes, under its own fixed per-call budget.

Every merge also receives the **full outline** (headings only, which is cheap),
so the model always knows the document's shape. That alone would have
prevented the "11-page summary" error.

With a ~60k input budget and notes of about 6k, two levels hold roughly 10 × 10
notes: about 100 units, or several hundred pages. A document beyond that is
committed as `partial`, with the uncovered pages and the reason stated. It is
not given a third level.

Budgets stay fixed per call and sized to a window the model handles safely.
What scales with the document is the number of groups. Presets therefore stay
static and keep their `definition_hash` identity.

The resolver gains a per-source **`contiguous`** option: on an ordered source,
the first item that does not fit ends selection rather than being skipped.
The merge presets use it, so a gap can never be silent.

### 5.6 Lineage-based coverage and honest reporting
- Every node records the children it was built from, and coverage is the set of
  pages reachable from the root.
- An analysis whose lineage misses a text page is refused, unless that page is
  recorded as omitted with its real reason: `requires_vision`,
  `visual_layout`, `budget`, `map_failed`, and so on.
- Warnings, narration and task detail are generated from that record. Narration
  counts omitted units *within* a document ("14 of 24 pages left out") instead
  of grouping them as a document.

### 5.7 Outputs for downstream readers
The final analysis has two forms:

- a **short abstract** of about 2k characters, which `planning.context` takes
  first (and which `planning.apm` / `planning.rcm` switch to once section-note
  search lands in phase 4, so planning detail does not regress in phase 3);
- the **full summary and audit notes**, for the Documents page and the report.

Planning reads specific obligations by searching the section notes, within its
own budget. `apm_document_candidates` stops being either/or: a `partial`
analysis is supplied **together with** search excerpts for its uncovered pages.

### 5.8 Search, kept separate from analysis
- Search chunks come from the same cleaned text and outline. The heading path is
  prepended to a chunk for matching only, never stored as part of the excerpt.
- Section notes are indexed as a second layer whose results point back to source
  text spans, so a reworded question can find the requirement it describes.
- The index's identity is text + chunker + embedding model. An analysis counts
  only when it adds indexed text (vision transcripts).
- Keyword and vector rankings are combined by reciprocal rank fusion instead of
  adding raw scores.
- **Embedding model: a packaging decision.** Bundling `onnxruntime`,
  `tokenizers`, `numpy` and model weights adds roughly 60–150 MB with a small
  quantised model, and more unquantised (an estimate, not measured). Indexing
  section notes and using rank fusion improve paraphrase recall without it, so
  they come first, and the embedding model is weighed separately. The spike
  supports this order. `bge-small-en-v1.5` over Docling's heading-aware chunks
  did **not** beat today's keyword search on the nine targeted queries (§7.4),
  and the reworded cloud-vendor query still missed. What did help was the
  heading path in each chunk.

### 5.9 Choosing the path per document (deterministic)
| Profile | Path |
|---|---|
| Fits one call | single call |
| Long narrative (policy, SOP, regulation) | outline → section notes → two merge levels |
| Evidence / forms | existing type → master → schema pipeline |
| Visual or table-heavy pages | vision, page by page, as leaves of their own type |

The path is chosen from page count, text density, layout signals and category,
with no model turn.

### 5.10 Lifecycle of section notes
- **`replace_document`** removes notes whose source sha1 no longer matches.
- **Prompt, worker or model upgrades** change the cache key, so affected notes
  are regenerated. Unaffected units are reused.
- **Auditor overrides** (`summary_override`, `audit_notes_override`) stay at
  the document level. A regenerated analysis becomes a candidate through the
  existing `candidate_analysis_id` mechanism, so an override is never silently
  replaced.
- **Mixed text and vision pages** are leaves of different types in the same
  tree. Their notes record how they were produced, and a vision-derived note
  carries `auditor_confirmed: false` as search transcripts already do.

### 5.11 What it buys
- Every page reaches the summary, or the gap is stated with its cause.
- Citation markers are unambiguous.
- About 10× fewer map calls on policy documents, and merge inputs that grow
  only with the number of IDs, not with excerpt text.
- Reusable section notes:
  - planning and RCM generation can cite specific obligations;
  - the assistant can answer "what does the SOP require for X?" from a note
    plus its source span;
  - a new version of a policy re-analyses only the units that changed.
- A foundation for **cross-document requirement mapping**: SBP requirement →
  policy clause → SOP step, with gaps stated. That would run on search plus one
  small, bounded call per requirement.

### 5.12 Invariants (to hold as tests)
- No silent drop: on an ordered source, any resolver omission either fails the
  unit or appears in coverage.
- Citation IDs are unique within a committed analysis.
- Per-call budgets are fixed and declared in static presets. The number of
  units scales with input size.
- Merge prompts carry citation IDs, never verbatim excerpts.
- The search index's identity does not depend on the narrative analysis.
- A page classified as visual or table-heavy is never analysed as plain text
  without being recorded as such.

### 5.13 Trade-offs
- Outline detection on badly formatted files is guesswork. Soft boundaries and
  the page-group fallback limit the damage.
- Typed notes can lose nuance; the free-text field keeps it.
- Two fixed levels cap document size at several hundred pages. Larger documents
  are reported as partial, not handled by a deeper tree.
- Classifying layout-heavy pages will misfire sometimes. Misses fall back to
  text analysis with a recorded reason.

## 6. Phasing

The step-by-step plan for each phase — code locations, tests, acceptance
checks and effort — is in
[document-analysis-implementation-plan.md](document-analysis-implementation-plan.md).
That plan also sets the build order: small stages, starting with the scanned
documents (2.4, 2.5) and taking the shortest path to the mapping in phase 5.

**Status (2 December 2026):**
- **Phase 1 is done**, committed in `3ded4fb`, and passed its live acceptance
  run on the Test workspace. Every text page now reaches the final analysis,
  coverage is derived from lineage, citation IDs are unique, and the search
  index stays `ready`. The run used 19 model calls instead of 124, and 106k
  prompt tokens instead of 222k.
- **The vision model is configured** (part of 2.6), so image-only pages are now
  read.
- **Phases 2–5 are planned**, in the staged order of the plan.

1. **Correctness — done.** Small changes to today's design.
   - Global citation IDs, renumbering existing chunk citations deterministically
     before reduction.
   - Lineage-based coverage, plus accurate warnings, narration and task detail.
   - The resolver's `contiguous` option on the reduction preset.
   - A level-1 merge capability over the existing per-page analyses.
   - Packing pages up to `ANALYSIS_CHUNK_CHARACTERS`.
   - Excerpts out of the reduction prompt, re-attached at commit.
   - Planning receives search excerpts alongside a `partial` analysis.
   - Leaving the analysis hash out of the search identity when the analysis
     carries no derived text.
   - Fixing the `document_categories` plan status.
2. **Extraction.**
   - An extractor interface with PyMuPDF4LLM behind it for PDFs and MarkItDown
     for DOCX, as optional dependencies. Today's extraction stays as the
     fallback.
   - The configured model declared vision-capable, and used as the only OCR:
     textless pages (our check) and visual pages (a layout signal) go to it,
     or are recorded as omitted when no vision model is configured.
   - Model transcripts stored per page in the extracted-text layer at
     intake, and the 20-page vision cap replaced by a sized budget.
   - The cleaned-text layer with its offset map.
   - Before committing: test on a genuine scan, a spreadsheet-exported and a
     non-Word PDF (§7.8).
3. **Structure.**
   - `outline_ready`, section units and durable section notes, with their
     lifecycle (§5.10).
   - The short abstract for planning.
4. **Retrieval.**
   - Section notes indexed and rank fusion.
   - Then a decision on bundling an ONNX embedding model.
5. **Cross-document.** Requirement mapping from regulation to policy to
   procedure.

## 7. Extraction library spike

**Question.** Can document structure (headings, tables, reading order) and OCR
come from an existing library, instead of the rules §5.2 first proposed?
Six libraries were run on the same files on this machine (Intel i7-1365U, 12
threads, CPU only, no GPU), each in its own scratch virtual environment. The
project's environment was not touched.

**Result.** Yes. Out of the box, three libraries found the document structure
almost perfectly (Docling, MinerU, Marker). After tuning (§7.5), PyMuPDF4LLM
with one numbering rule and RapidOCR on textless pages matched them: every
contents entry, the right heading levels, and the most complete text. It was
also 2–4× faster than the tuned Docling. Because the workbench is internal
only, its AGPL licence is acceptable, and it is the recommended extractor.
The configured chat model, used as OCR, beat every local engine on scans and
was the only one that could read a flowchart, so it replaces local OCR
entirely.

### 7.1 Corpus and measures
| File | What it tests |
|---|---|
| C6-Annex-II (24 pp) | regulator circular, Roman-numeral sections |
| Outsourcing SOP (51 pp) | numbered clauses to 4 levels, tables, 7 swimlane flowcharts, image-only p51 |
| Policy for Outsourcing (45 pp) | change summary + full policy in one file, comparison tables, image-only p45 |
| C6 pages 6–13 rasterised to 150 dpi, no text layer | a scanned document |
| *User Guide of Audit Workbench V1.docx* | DOCX headings and tables |

- **Heading recall:** the 70 entries of the three PDFs' own contents pages
  (15 + 19 + 36), fuzzy-matched against each tool's headings, excluding headings
  found on the contents pages themselves. A regex baseline over today's
  extracted text (numbered lines) scored 64/70 but returned 263 candidate
  headings, 174 of them on the SOP alone.
- **Levels follow numbering:** whether `4.1` sits deeper than `4.`.
- **OCR:** share of the original words recovered from the rasterised pages.
- **Completeness:** share of the words in today's extraction present in the
  tool's Markdown. Running headers and footers count as lost, so about 3–4% loss
  is expected from a tool that strips them.
- **Speed:** seconds per page. Docling and MinerU were timed after a warm-up
  run. Xberg and Marker were not, and the scanned file ran first for both, so
  their scanned-page times may include loading or downloading models.

### 7.2 Licences
| Library | Version | Code | Model weights | Internal use at a large company |
|---|---|---|---|---|
| Docling | 2.155 | MIT | IBM layout and table models, published as open (licence to confirm on the model cards) | Permitted |
| MarkItDown | 0.1.9 | MIT | none | Permitted |
| PyMuPDF4LLM | 2.2 | **AGPL-3.0** or paid Artifex licence (PyMuPDF) | bundled layout model (`pymupdf-layout`, licence not stated in its metadata) | **Accepted: internal use only.** Revisit before any distribution |
| RapidOCR | 3.10 | Apache-2.0 | PP-OCR ONNX models | Permitted |
| Marker | 2.2.1 | Apache-2.0 | **Modified OpenRAIL-M**: free for research, personal use and organisations under $5M funding/revenue | Commercial licence needed |
| MinerU | 4.2.3 | MinerU Open Source License (Apache-2.0 plus conditions) | not stated in the licence | Commercial licence needed once the group's consolidated monthly revenue exceeds $20M |
| Xberg | 1.5.4 | MIT | downloads ONNX layout and OCR models | Permitted (model licences to confirm) |

MinerU also ships with **anonymous usage telemetry on by default** (sent to
`mineru.net`) and an optional remote parsing service. In the spike, telemetry
was turned off with `MINERU_TELEMETRY_DISABLED=1` before first start, and
remote parsing was never enabled.

### 7.3 Results
| | Docling | MinerU (basic) | Marker (fast) | PyMuPDF4LLM | Xberg | MarkItDown |
|---|---|---|---|---|---|---|
| Heading recall, 70 entries | **70** | **70** | 69 | 66 | 28 | 0 |
| Levels follow numbering | no (all level 1) | no | no | **yes (16/16)** | not measurable (too few headings matched) | n/a |
| Scanned pages, OCR word recall | 0.82 | **0.95** | 0.94 | 0 (needs Tesseract) | 0.94 | 0 |
| Recovered image-only Policy p45 | yes | yes | yes | no | only with per-page OCR | no |
| Page numbers kept | yes | yes | yes | yes | yes | no (lost on 2 of 3) |
| Flowchart text (SOP p43–49) | in its document model, **not in its Markdown export** | **dropped** | kept | kept | kept | kept, flat |
| Completeness, SOP | 0.89 (Markdown) | 0.89 | **0.98** (only headers lost) | 0.99 | 0.97 | 0.95 |
| s/page, born-digital, OCR on | 2.5–7.3 | 2.3–2.8 | **1.0–1.3** | 0.7–0.9 | 1.3–2.1 | 0.2–0.3 |
| s/page, born-digital, OCR off | 2.4–3.5 | – | – | – | – | – |
| s/page, scanned | 19.3 | 5.8 | 7.1 | – | 13.6 | – |
| DOCX headings (36 in the file) | 36 | 36 (flash tier) | fails (needs `weasyprint`) | 45 (9 more than the file's) | 36 | 36 |
| Install size (venv) | 1.2 GB (PyTorch CPU) | 0.6 GB + 0.8 GB models | 0.5 GB + models | 0.2 GB | 0.15 GB + models | 0.18 GB |
| How it runs | in process | background server and parse-server | CLI or in process | in process | in process (Rust) | in process |

Notes:

- **Docling** found every contents-page entry, plus the sub-sections the
  contents pages leave out (4.7.1, 4.8.1–4.8.10, the annexure items). It
  produced no sentence fragments as headings. It also found the Board minutes
  extract on Policy p13 as a heading. Running OCR over a logo on every page
  doubled its time on the SOP, which is why §5.1 limits OCR to pages and
  regions without text. Its table model dropped every text cell of some
  tables with a warning ("190 of 190 pdf cells matched neither a row nor a
  column band… dropped") when OCR was off. That is a known risk to check on
  table-heavy files.
- **MinerU** is as accurate as Docling and has the best OCR. In practice it is
  awkward to embed:
  - it is a local document library with its own background server;
  - by default it parses only the first 10 pages;
  - it refused to start while its configuration folder was writable by other
    users;
  - its higher-quality tier's 1.2B model failed to download and corrupted the
    environment it was installed in;
  - it silently drops flowchart and form text.
- **Marker** gave the best overall result: complete text, near-perfect
  headings, good OCR, and 3–5× faster than Docling. It would be the technical
  first choice if a commercial licence for its weights were bought.
- **PyMuPDF4LLM** is the only tool that set heading levels from numbering, and
  it is fast. Out of the box it had no OCR, because it looks for Tesseract or
  RapidOCR and neither was installed. Its four misses were all classification,
  not lost text (§7.5).
- **Xberg** has the broadest feature set (OCR backends, chunking, embeddings,
  redaction) and is MIT licensed. On these files, however, its headings were
  weak: 1 of 15 on C6-Annex-II. Its alternative layout model failed to download,
  so that variant is untested.
- **MarkItDown** is good for DOCX and other Office files. For PDFs it returns
  flat text with no headings and, on two of three files, no page breaks. It
  cannot serve page-cited evidence from a PDF.

### 7.4 Chunking and retrieval
- **`HybridChunker` (Docling) for search chunks.** At 512 tokens it produced
  249 chunks for the three PDFs, 248 of them carrying their heading path.
- **Not for analysis units.** At a 6,000-token limit it still produced 45, 71
  and 54 chunks, because it merges only peers under one heading. Packing into
  units of about 6k tokens stays our own step (§5.3).
- **Embeddings did not help on this test.** Ranks of the target page, top 6
  only:

| Query | Target | Today | bge-small | bge-small + keyword (rank fusion) |
|---|---|---|---|---|
| due diligence of cloud service provider | SOP p25 | 1 | 1 | 5 |
| what checks before hiring a cloud vendor | SOP p25 | – | – | – |
| BPRD Circular No. 01 of 2023 | SOP p40 | 1 | 1 | 1 |
| IT outsourcing approval flow BITC | SOP p48 | 1 | – | – |
| risk assessment … at onboarding … | Policy p20 | 1 | 2 | 1 |
| roles and responsibilities of contracting parties … | Policy p33 | 4 | 2 | 2 |
| data centre operations | Policy p42 | 1 | 1 | 1 |
| storage of account opening forms | C6 p15 | 4 | – | 6 |
| SWIFT messages authorization | C6 p22 | 2 | 3 | 3 |

  Nine queries are too few to settle the question. They do not, however,
  support bundling an embedding model ahead of section notes and rank fusion
  (§5.8). The heading paths helped on open questions: "who approves material
  outsourcing" returned "7. Approvals" and "10. Material Outsourcing". Note
  also that the first row (`due diligence of cloud service provider`: rank 1 in
  both `Today` and `bge-small`, yet rank 5 in `bge-small + keyword`) is
  mathematically inconsistent with standard RRF over the same chunk set—likely
  due to fusing across different chunkers or a bug in the spike script—and
  should be verified before implementing rank fusion in phase 4. *Resolved
  (plan step 4.3):* the "Today" column was typed in from the live app. The
  keyword list the spike fused was its own BM25 over Docling's chunks, which
  is not shown, so no chunk was first in both lists it fused.

### 7.5 Tuned configurations and OCR backends
The first round ran each library with its defaults. This round tuned the two
candidates that remained, Docling (MIT) and PyMuPDF4LLM (AGPL, accepted for
internal use), with RapidOCR as the local OCR engine for both. All timings
are after a warm-up, on all three PDFs.

| Configuration | Headings (of 70) | Levels follow numbering | Policy p45 sign-offs | Completeness (C6 / SOP / Policy) | s/page (C6 / SOP / Policy) |
|---|---|---|---|---|---|
| Docling, defaults (OCR on all image regions, 4 threads, accurate tables) | 70 | no | yes | 0.96 / 0.89 / 0.97 | 1.5 / 7.3 / 7.9 |
| Docling, 12 threads | 70 | no | yes | – | 1.5 / 8.0 / 7.7 |
| **Docling, tuned** (OCR only on textless pages, 12 threads, fast tables) | 70 | no | yes | 0.96 / 0.89 / 0.98 | 1.4 / 2.2 / 3.2 |
| PyMuPDF4LLM, defaults (no OCR engine installed) | 66 | yes | no | 1.00 / 0.99 / 0.99 | 0.7 / 0.9 / 0.9 |
| PyMuPDF4LLM + numbering rule + RapidOCR, library decides OCR | 70 | yes (24/25) | yes | – | 0.6 / 4.0 / 3.6 |
| **PyMuPDF4LLM + numbering rule + RapidOCR on textless pages only** | **70** | **yes (24/25)** | **yes** | **1.00 / 0.99 / 0.99** | **0.5 / 0.8 / 0.9** |

- **The numbering rule** (§5.2) promoted SOP "4. Procedures…" and
  "7. External Reference" and Policy "6.5. Risk & Credit Policy", which the
  library had rendered as bold text. It also recovered SOP 4.8.1–4.8.10, of
  which the library alone found 4. Docling finds the same headings but marks
  them all at one level, so it needs the levels half of the rule anyway.
- **Who decides what needs OCR matters more than which engine.** Docling's
  `DEFAULT` OCR mode already OCRs only regions the text layer does not cover;
  the logo on every SOP page still counted as one. PyMuPDF4LLM's own decision
  model sent 44 of the SOP's 51 pages to OCR. Checking the text layer
  ourselves (fewer than 40 characters), and OCRing only those pages, found
  exactly p51 and p45, and made both libraries 2–5× faster with nothing lost.
  More threads alone made no difference to Docling.
- **Tuned Docling is still 2–4× slower** than tuned PyMuPDF4LLM, and its
  Markdown keeps less of the text (0.89 on the SOP: the flowchart text sits in
  its document model, not its export).

**OCR engines on the rasterised C6 pages (word recall, s/page):**

| Engine | Word recall | s/page | Notes |
|---|---|---|---|
| RapidOCR via Docling, small model (`ch` or `en`) | 0.82 | 14–15 | runs words together ("II.APPLICABILITY", "MATERIALOUTSOURCING") |
| RapidOCR via Docling, medium model | 0.91 | 274 | too slow to use |
| RapidOCR via PyMuPDF4LLM (`eng`, 200 dpi) | 0.93 | 8.3 | |
| MinerU basic (first round) | 0.95 | 5.8 | |
| **Configured model `gpt-6.1-sol-2`**, page image at 150 dpi | **0.99** | 10–14 typical, one page 87 | a remote call per page |

**The configured model as OCR.** Through the app's own `llm.chat` and
`llm.image_part`, the configured model accepted page images and:

- transcribed the scanned pages at 0.98–1.00 word recall per page, with
  headings marked;
- read the Policy p45 sign-off sheet, approvers and titles, including
  handwritten dates ("14.4.23");
- turned the SOP p48 flowchart into its swimlanes, each step, and the arrows
  with their decision labels ("APPROVED", "DEFERRED", "NOT AN IT OUTSOURCING
  ARRANGEMENT"). No local engine produced more than scattered words for that
  page.

It is not declared vision-capable, so the run's vision profile was marked
unavailable and the two image-only pages were skipped. Declaring it
(`AGENT_VISION_PROVIDER=lmstudio`, `AGENT_VISION_MODEL=gpt-6.1-sol-2`,
`AGENT_VISION_CAPABILITIES=vision`) enables the existing vision path with no
code change. The model rejects `temperature=0` and accepts only its default.
Page images go to the same remote endpoint that already receives every
document's extracted text, so it adds no new data boundary. It does add a
model call per page, about 300 KB per image at 150 dpi.

### 7.6 Does the heading rule generalise?
The numbering rule was written after looking at the three test files, so it
was retested on 20 documents it had never seen. They came from the SBP
regulations and the bank's policy folders, 885 pages in all: SBP circulars and
Basel guidance, the bank's financial-crime-compliance standards and
compliance policy, two ICAAP reports, and a remittance SOP. They span Word,
"Print to PDF", Acrobat, and a scanner's text layer. Ground truth was the
author's PDF bookmarks where a document has them (4 documents) and the
contents page otherwise (16). PyMuPDF4LLM ran with no OCR, once alone and once
with the rule, all locally.

| Measure | Library alone | Library + rule |
|---|---|---|
| Contents entries found, 16 documents, 481 entries | 439 (91.3%) | 447 (92.9%) |
| Bookmark entries found, 3 documents, 138 entries | 111 (80.4%) | 111 (80.4%) |
| Parent/child order matches the bookmarks, 35 pairs | **32** | 25 |
| Lines promoted to headings, 20 documents | – | 19: 9 in the ground truth, about 9 real sub-headings the contents pages omit, about 1 false (a bold numbered stress-test scenario) |
| Seconds per page | 0.49–1.0 (0.73 weighted) | same |

The fourth bookmarked document, Basel Annex C8, was left out of the bookmark
rows. Its bookmarks are not a usable ground truth: a formula and a table row
are bookmarked as headings, with inconsistent levels.

What this shows:

- **The library does the structural work.** On unseen documents it found
  91% of contents entries alone. On the three original files it found 94%.
  The headline figures for the original three overstate how much the rule
  contributes.
- **Promotion generalises, modestly and safely.** It added 8 entries in 481
  and about one false heading in 20 documents. It is worth keeping because it
  costs nothing, not because it changes the outline much.
- **Levels from numbering did not generalise.** It was tuned to three files
  numbered `1.`, `4.1`, `4.7.1` throughout. On unseen documents with
  `PART I:`, lettered sections and unnumbered headings, it overrode better
  levels the library already had. §5.2 now keeps the library's levels.
- **What neither finds.** The remaining misses are headings written as
  `PART I:` or `PART-II`, `ANNEXURE A:`, lettered sections (`A. Transitional
  Arrangements`), `G-3:` style codes, unnumbered run-in titles ("Governance
  Structure:"), and one document whose numbered sub-sections are styled like body
  text. Extending the rule to those patterns would start matching ordinary
  lettered lists and labels, which is how a rule becomes fitted. The better
  response is to treat outline headings as **soft boundaries** (§5.2): a missed
  heading makes a unit slightly larger, it does not lose text.

### 7.7 Recommendation
1. **PDFs: PyMuPDF4LLM** (with `pymupdf-layout`) behind an extractor
   interface. Keep today's `pypdf`/`pypdfium2` extraction as the fallback and
   keep `text` / `extracted_text_sha1` unchanged for legacy compatibility,
   resolving structured-Markdown citations against the stored `markdown` layer
   (§5.1). AGPL is accepted because the workbench is internal only; record that
   decision so it is revisited before any distribution.
2. **A small promotion rule** in `outline_ready` (§5.2): bold numbered lines
   become headings. Heading levels stay the library's. About 15 lines, and
   worth 1–2 points of recall on unseen documents (§7.6).
3. **No local OCR. The configured model is the only OCR**, through the
   existing vision path once declared vision-capable. It reads textless pages
   (chosen by our text-layer check, not the library's decision model) and
   visual pages (chosen by a layout signal). Its transcripts are stored per page
   at intake, the 20-page vision cap becomes a sized budget, and without a
   vision model those pages are recorded as omitted (§5.1). RapidOCR remains a
   tested option should an offline deployment ever need one: 0.93 word recall,
   about 8 s per page, roughly 180 MB more to install.
4. **Budget the model OCR.** Each textless or visual page is one call: about
   10–14 s and a ~300 KB image at 150 dpi. A couple of sign-off pages per
   engagement is negligible; a 200-page scanned bundle is about 200 calls,
   roughly 10 minutes at a concurrency of 4, plus its token cost.
5. **DOCX: MarkItDown** (MIT): correct headings and levels, tables, 1.5 s.
6. **Docling stays the MIT alternative** if the licence position changes. Use
   its tuned configuration (§7.5) and read its document model rather than its
   Markdown export.
7. **Do not adopt MinerU, Marker or Xberg.** MinerU and Marker need
   commercial licences at this organisation's size, and MinerU also has a
   telemetry default and operational friction. Xberg found too few headings.
8. **Run extraction as a background job at intake,** the way search indexing
   already runs. Expect under 1 s per born-digital page locally, plus 10–14 s
   for each page sent to the configured model.

### 7.8 Limits of the spike
- **Corpus.** The library comparison (§7.3–§7.5) used three Word-exported PDFs,
  one synthetic scan and one DOCX. The heading test (§7.6) widened that to 20
  unseen regulatory and bank documents from several producers, but only for
  PyMuPDF4LLM. Genuine scans (the folders hold several image-only policies),
  spreadsheet or design-tool exports, and non-English documents are still
  untested.
- **Recall more than precision.** Heading recall was measured against contents
  pages and bookmarks. Extra headings were judged by hand, and contents-page
  parsing itself can miss or split entries.
- **Model licences.** The licence of `pymupdf-layout` (PyMuPDF4LLM's layout
  model) is not stated in its package metadata, and those of Docling's and
  Xberg's model weights are taken from the packages' own descriptions. They need
  confirming before bundling.
- **The configured model was tested on ten pages only:** eight scanned pages,
  the sign-off sheet and one flowchart. Its cost and throughput across a whole
  engagement are estimated from those, not measured.
- **Repeatable.** The scripts and outputs are in the session scratchpad, not in
  the repository.
