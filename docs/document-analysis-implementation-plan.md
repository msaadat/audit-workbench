# Document Analysis: Delivered Architecture & Capability Map

All phases of the document-analysis architecture (Phases 0–5 and Evidence V1–V5;
Stages A1–A3 and B–L) are complete as of December 2026. For the underlying
design rationale, invariants, and technology decisions, see
[document-analysis-evaluation.md](document-analysis-evaluation.md). For exact
capability bindings, presets, and run-time execution rules, see
[audit-workflow-graph.md](audit-workflow-graph.md).

---

## 1. Pipeline & Artifact Topology

Document processing splits cleanly after extraction, transcription, and
categorisation into a **prose branch** (policies, SOPs, regulations) and an
**evidence branch** (vouchers, invoices, receipts, statements):

```text
documents.text_ready
  └─► documents.pages_transcribed
        ├─► documents.outline_ready ──────────────────────────┐
        └─► documents.categorized                             │
              ├─► (prose)   documents.analysis_chunks_ready ◄─┘
              │               ├─► documents.analysis_groups_merged ─► documents.analysis_generated
              │               └─► documents.requirements_registered ─► documents.requirements_mapped (on request)
              └─► (evidence) documents.segmented ─► documents.types_classified ─► documents.evidence_read ─► documents.schemas_stamped
```

- **Audit graph integration:** the prose and evidence generation capabilities
  are declared once in `documents_workflow_v1` and composed into
  `audit_workflow_v3` (38 capabilities total). Auditor review
  (`documents.analysis_reviewed`) and regulatory gap mapping
  (`documents.requirements_registered` / `documents.requirements_mapped`) stay
  off the default audit graph and run only when explicitly requested.
- **Deterministic routing by document profile:**
  - *Long prose documents* follow outline → durable section notes → two-level
    bounded merge.
  - *Transaction evidence* follows multi-voucher pack segmentation → closed-catalog
    typing → whole-document reading against an accumulating type master →
    guarded schema stamping.
  - *Textless and visual-layout PDF pages* transcribe once per page at intake
    under a sized per-run vision budget.

### Durable On-Disk Stores

| Store | Purpose | Cache / Staleness Key |
|---|---|---|
| `Documents/.extracted/<id>.json` | Raw plain text (`text`), structured `markdown`, layout `regions`, `picture_share`, `headings`, and per-page vision `transcript` | Source `sha1` + `LAYOUT_VERSION`; raw `extracted_text_sha1` preserved across upgrades |
| `Documents/.outline/<id>.json` | Deterministic headings, section spans, embedded-document boundaries, and informational PDF bookmarks | `extracted_text_sha1` + `transcript_sha1` + outline version |
| `Documents/.analysis/<id>/sections/<unit_text_sha>.json` | Durable typed section notes reused across runs and document revisions | Unit text hash + worker/prompt hash + model profile + schema version |
| `Documents/.segments/<id>.json` | Multi-voucher pack segmentation map generating inventory sub-documents (`parent_id`, `page_range`) | Source `sha1` + `transcript_sha1` + segmentation version |
| `Documents/.requirements/<basis>.json` | Regulation-to-policy/procedure requirement verdicts with citations on both sides | Source & target section-note hashes + worker/prompt/profile identity |

---

## 2. Delivered Phases

| Phase | Scope | Architectural Outcome |
|---|---|---|
| **0 — Measurement** | Run diagnostics | Repeatable run report measuring calls, tokens, lineage coverage, citation uniqueness, and search state. |
| **1 — Correctness & Bounded Merge** | Phases 1.1–1.9 | Global per-unit citation IDs; excerpts removed from merge prompts and re-attached at commit; `contiguous` ordered sources; two-level bounded merge (`analysis_groups_merged` → `analysis_generated`); lineage-based coverage and accurate omission narration; partial analyses paired with uncovered-page search excerpts in planning; search staleness decoupled from narrative summaries. |
| **2 — Structured Extraction & Model OCR** | Stages A1, A2, B, C, J (2.1–2.6) | PyMuPDF4LLM (PDF) and MarkItDown (DOCX) stored alongside raw text with zero hash churn; canonical Markdown read and cited directly; per-page intake transcription (`documents.pages_transcribed`) for textless PDF pages, and for visual-layout (`picture_share ≥ 0.25`) pages of prose documents only when a vision profile is configured (an evidence reading takes a page's own text, so a picture-heavy voucher page is never transcribed), under a sized per-run budget (default 500); vision profile configurable via env and settings UI; graceful text-only fallback with `visual_layout_text_only` coverage when vision is unconfigured. |
| **3 — Outline & Durable Section Notes** | Stages D, E, F, G (3.1–3.5) | Deterministic `documents.outline_ready`; section-packed analysis units; durable typed section notes (`requirements` with `evidence_expected`, `roles`, `exceptions`, `defined_terms`, `governance`); outline-parent level-1 grouping with compact document outline in every merge call; concise planning abstract feeding `planning.context`, with abstract + searched section notes feeding `planning.apm` and `planning.rcm`. |
| **4 — Retrieval & Embeddings** | Stages H, K (4.1–4.4) | Outline-aligned search chunks with heading-path matching and unmodified verbatim spans; durable section notes indexed as a second search layer (`origin: section_note`) resolving to source spans; reciprocal rank fusion combining keyword and semantic rankings; offline `bge-small-en-v1.5` embeddings (`fastembed`) with non-blocking background re-embedding on model changes. |
| **5 — Requirement Mapping** | Stage I (5) | On-request `documents.requirements_mapped` extracting regulatory requirements from section notes, retrieving candidate target clauses per document, and judging coverage in bounded per-requirement calls; durable verdicts feed RCM criteria and the Documents UI. |
| **V — Evidence Documents** | Stages A3, L (V1–V5) | **V1:** Scanned vouchers transcribed before typing while retaining page images at read time. **V2:** Evidence reading coverage counts pages that produced cited fields (`supplied_not_read` for unread pages). **V3:** `documents.segmented` splits multi-voucher packs into typed sub-documents deterministically (title lines, primary IDs, bookmarks) with a single bounded model fallback; a pack already read whole before it was split records `superseded_reading_type`, and the run warns to revise that type's vocabulary, since masters only grow. **V4:** Schema stamping holds cross-type or high-growth single-document field additions in `held_fields` for auditor accept/reject review without bumping schema version. The first stamp is guarded too (from three documents read): fields two documents state are the baseline, and one document's additions are measured against it. A held field stays held until a person decides it. **V5:** Automated fixture builder and acceptance checks for scanned, packed, and mixed vouchers; the script runs on a copy that gets its own uid, never inside the source. |

---

## 3. Lifecycle, Governance & Boundaries

- **Non-destructive migration:** existing analyses remain readable, extractions
  upgrade lazily without altering `extracted_text_sha1`, and auditor overrides
  stay protected via candidate analyses (`candidate_analysis_id`).
- **Content-addressed reuse & cleanup:** replacing a document preserves
  unchanged section notes for citation-verified reuse and prunes obsolete notes
  on reduction commit; replacing or removing a document cascades cleanup across
  its outline, section notes, requirement mappings, segmentation sidecar, and
  sub-documents.
- **Provenance of model transcripts:** every search hit, citation, and evidence
  value sourced from a vision transcript carries
  `evidence_kind: model_generated_transcription` and `auditor_confirmed: false`.
- **Intentional ceilings:**
  - *Narrative documents* merge in at most two bounded levels; larger files
    commit honestly as `partial` with `merge_budget` omissions.
  - *Evidence documents* are read in one call within fixed text and image bounds
    (`EVIDENCE_READ_CHARACTERS`, `EVIDENCE_READ_VISUAL_MEDIA`). Pack
    segmentation keeps multi-voucher files within these bounds; single-voucher
    windowed reading for very long line-item invoices remains future work.
