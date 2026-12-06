# Document Analysis: Evaluation & Architecture

Architectural summary of the evaluation, library selection, and target design
that shaped Audit Workbench's document-analysis pipeline (December 2026). For
the delivered phase map and capability layout, see
[document-analysis-implementation-plan.md](document-analysis-implementation-plan.md);
for stage-by-stage workflow contracts, see
[audit-workflow-graph.md](audit-workflow-graph.md).

---

## 1. Why the Original Pipeline Changed

Evaluating the original page-by-page pipeline against real regulatory circulars,
SOPs, policies, and transaction vouchers surfaced seven architectural defects:

1. **Silent truncation at reduction.** A single-shot reduction with a fixed input
   budget dropped everything past roughly the first ten pages, while an
   ordered-source skip-and-continue rule introduced silent mid-document gaps.
2. **Dishonest coverage.** Coverage was computed from map outputs rather than
   from what actually reached the final analysis, marking truncated summaries as
   `complete` and misreporting omitted pages as omitted documents.
3. **Colliding citation IDs.** Each chunk numbered citations locally from `c1`,
   leaving inline `[cN]` markers ambiguous across pages after merging.
4. **Structure lost at extraction.** Plain-text extraction flattened multi-column
   tables, scrambled swimlane flowcharts, dropped DOCX heading hierarchy, and
   routed pages to vision strictly by character count—never seeing diagram pages
   or scanned vouchers.
5. **Run-local intermediates.** Map outputs lived only as ephemeral run sidecars
   and could not be reused across re-runs, searched directly, or consumed by
   planning and cross-document checks.
6. **Effectively keyword-only retrieval.** Additive scoring drowned out the
   legacy hashing vector signal, causing paraphrased audit questions to miss,
   while narrative summaries unnecessarily marked search indexes stale.
7. **Evidence-path gaps.** Scanned vouchers were excluded before typing,
   multi-voucher PDF packs were typed as a single voucher and widened that
   type's schema, and evidence coverage counted pages supplied rather than pages
   that produced cited fields.

---

## 2. Architecture

**Core idea.** Treat a long narrative document as a tree of sections rather than
a flat list of pages, and treat evidence files as typed transaction records
split at voucher boundaries.

```text
Prose:
  text_ready ─► pages_transcribed ─► outline_ready ─► analysis_chunks_ready ─► analysis_groups_merged ─► analysis_generated
                      │                                     │                                                  │
                      ▼                                     ▼                                                  ▼
                 categorized ──────────────────────► search index (sections + notes)                 requirements_mapped
                      │                                                                                   (on request)
Evidence:             ▼
                  segmented ─► types_classified ─► evidence_read ─► schemas_stamped
```

### 2.1 Structured Extraction & Model-as-OCR
- **Structure-preserving extraction behind a stable fallback.** PDFs extract
  per-page Markdown, headings, layout regions, and picture share through
  PyMuPDF4LLM (`pymupdf-layout`); DOCX files extract Markdown, headings, and
  tables through MarkItDown. The original plain-text layer and its hash remain
  untouched as a fallback and for backwards compatibility, while citations from
  structured Markdown resolve against the stored canonical Markdown layer (with
  running headers and footers stripped cleanly before storage).
- **Configured vision model as the only OCR.** No local OCR engine is bundled.
  Two classes of PDF pages route to vision transcription under a sized per-run
  budget: **textless pages** (scans and signed sheets below the text threshold)
  and **visual-layout pages** (flowcharts and diagrams exceeding the
  picture-share threshold).
- **Per-page transcripts stored at intake.** Vision transcripts are written once
  per page onto the extraction record (`origin: model_transcript`,
  `auditor_confirmed: false`) so scanned content is searchable, citable, and
  reusable before analysis or evidence typing. Without a vision profile,
  textless pages are omitted with explicit reasons and visual-layout pages stay
  in text chunks with `visual_layout_text_only` coverage.

### 2.2 Deterministic Document Outline
- Built locally with zero model calls from extracted headings, keeping the
  extraction library's heading levels and applying only a minimal bold numbered
  clause promotion rule, contents/running-title cleanup, embedded-document
  detection (page-number restarts), and a fixed page-group fallback when no
  headings exist.
- Headings act as **soft packing boundaries**, never cache keys, so improvements
  to outline heuristics do not invalidate cached analyses.

### 2.3 Section Units & Durable Typed Section Notes
- Consecutive outline sections are packed into bounded units without splitting
  fitting clauses, keyed by content hash (`unit_text_sha`).
- Each unit produces a durable, typed section note (`purpose`, `requirements`
  with actor/action/timing/threshold/expected evidence, `defined_terms`,
  `roles`, `cross_references`, `exceptions`, `governance`, and free-text
  `notes`) cached by unit text, worker/prompt, model profile, and schema
  identity.
- **Global citation IDs** are assigned deterministically per unit before any
  merge. **Verbatim excerpts stay out of merge prompts**—merge calls see only
  citation IDs and page numbers, and verbatim excerpts are re-attached at commit.
- Note size uses a soft warning target rather than a hard cap so dense
  regulatory clauses are never dropped to satisfy a character limit.

### 2.4 Two-Level Fixed-Budget Merge
- Merging uses two declared stages with fixed per-call budgets:
  1. **Level 1 (`analysis_groups_merged`):** groups section notes by outline
     parent (recursively descending when a single parent exceeds budget; skipped
     when all notes fit one call).
  2. **Level 2 (`analysis_generated`):** merges group digests (or notes directly)
     into the final summary, audit notes, and a short **planning abstract**.
- Every merge call receives the compact **document outline** so the model always
  sees the full shape of the document.
- Ordered merge sources are marked **`contiguous`**: the first candidate that
  exceeds the budget stops selection and records omissions for the remainder so
  mid-document gaps cannot occur silently.

### 2.5 Lineage Coverage & Downstream Planning
- Coverage is derived strictly from lineage—the pages reachable from the final
  committed artifact—with explicit omission reasons (`document_requires_vision`,
  `visual_layout_text_only`, `merge_budget`, `map_unit_failed`,
  `group_merge_failed`, `visual_page_limit_reached`, `page_limit`).
- Planning context consumes the short **abstract** so multi-document engagements
  fit their budget cleanly; APM and RCM authoring combine the abstract with
  searched section notes and clauses, and partial analyses supply search
  excerpts from uncovered pages alongside the summary.

### 2.6 Retrieval & Cross-Document Mapping
- **Outline-aligned search chunks:** chunks follow section boundaries; the
  heading path is prepended for matching only while stored excerpts and offsets
  remain verbatim source slices.
- **Two-layer index with rank fusion:** durable section notes are indexed as a
  second layer (`origin: section_note`) resolving back to their cited source
  spans. Keyword (BM25 + exact/identifier boosts) and vector rankings combine
  via reciprocal rank fusion, using an offline `bge-small-en-v1.5` ONNX model
  (`fastembed`) with non-blocking background re-embedding on model changes.
- **Independent index identity:** search staleness tracks extracted text,
  transcripts, outline, section notes, chunker, and embedding model—never
  narrative summaries alone.
- **Requirement mapping:** an on-request capability extracts requirements from a
  regulation's section notes, retrieves candidate clauses from target policies
  and procedures, and judges each requirement in a bounded call with citations
  to both sides, persisting durable verdicts that feed RCM criteria.

### 2.7 Evidence Documents: Scans, Packs, Coverage & Schema Stability
- **Scanned vouchers** run through intake page transcription before
  categorisation and typing, while still passing page images to the evidence
  reader so stamps and signatures are captured.
- **Multi-voucher packs** are split before typing (`documents.segmented`) using
  deterministic signals first (voucher title lines, primary voucher IDs, PDF
  bookmarks) and a single bounded model call only when signals disagree or are
  absent. Each part becomes an inventory sub-document (`parent_id`,
  `page_range`) with its own type, reading, and schema stamp, while single-page
  vouchers and prose documents incur zero overhead.
- **Evidence coverage** counts only pages cited by extracted field values,
  flagging unread supplied pages as `supplied_not_read` (`partial`).
- **Schema stability guard** prevents one document from reshaping a type's
  vocabulary: fields already owned by another type or single-document additions
  exceeding growth bounds are placed in `held_fields` for auditor accept/reject
  review without bumping `schema_version` or `schema_hash`.

---

## 3. Architectural Invariants & Trade-offs

### Invariants
- **No silent drop:** on an ordered source, every budget omission either fails
  the unit or is reported in lineage coverage.
- **Unique citations:** citation IDs are globally unique within any committed
  analysis, and merge prompts never carry verbatim excerpt bodies.
- **Static per-call budgets:** presets stay fixed and hash-stable; document
  scale is absorbed by the number of units and level-1 groups.
- **Honest modality reporting:** visual/layout-heavy pages and unread evidence
  pages are never silently treated as fully read text.
- **Schema stability:** a single outlier voucher cannot silently bump or widen a
  shared document type's schema.

### Trade-offs
- **Two-level merge ceiling:** very large documents exceeding two bounded levels
  commit honestly as `partial` rather than introducing dynamic tree depth.
- **Soft outline boundaries:** poorly formatted PDFs fall back to fixed page
  groups; a missed heading only widens a unit and never drops text.
- **No local OCR fallback:** relying exclusively on the configured vision model
  eliminates ~180 MB of local OCR dependencies and handles flowcharts and
  handwriting, at the cost of requiring a vision profile for scanned pages.
- **AGPL internal-use boundary:** PyMuPDF4LLM is AGPL-3.0, accepted for internal
  use only; any external distribution requires switching to the MIT fallback
  (Docling) or licensing PyMuPDF.

---

## 4. Technology Selection Summary

| Concern | Chosen | Rationale & Alternatives |
|---|---|---|
| PDF structure & Markdown | **PyMuPDF4LLM** (`pymupdf-layout`) | Best heading-level fidelity, ~91–93% heading recall on unseen circulars/policies, <1 s/page on CPU, preserves flowchart text. **Docling (MIT)** remains the fallback if licence posture changes; **MinerU** and **Marker** rejected on commercial-licence and operational grounds; **Xberg** had weak heading recall. |
| DOCX structure | **MarkItDown** (MIT) | Preserves native heading levels and tables cleanly in ~1.5 s without PDF conversion overhead. |
| OCR & diagram reading | **Configured vision model** | Outperformed local OCR (RapidOCR) on scanned pages and uniquely recovered flowchart swimlanes, arrows, and handwritten sign-off dates; avoids bundling local OCR stacks. |
| Semantic embeddings | **`bge-small-en-v1.5`** via **`fastembed`** | Compact quantised local ONNX model (66 MB, 384-d) loaded strictly offline with full RRF weight (`1.0`), falling back cleanly to local hashing when absent. |
