# Backend capability review and modularization roadmap

**16 December 2026 · Current baseline `56bc995` · Original review `115c438`**

**Keep the existing execution engine and lean into the steering loop.** Reuse is strongest inside a workflow. Annual Plan already shares document analysis with Audit; the next high-value step is letting risk revision consume a cited planning reading without repeating the analysis.

**The primary target is pragmatic [Level 3 orchestration](#5c-agent-driven-orchestration-over-the-steering-loop).** A user describes a result in ordinary language, the steering loop discovers allowed goals and actions from one unified registry, previews work, and either runs a tested static recipe or chains bounded existing runs while checking receipts between steps. **Do not build a general dynamic cross-graph DAG compiler** unless loop-level chaining and a small set of static recipes prove insufficient. Keep the application as a local-first modular monolith, and decompose existing monolithic glue modules as they are touched rather than wrapping new registries around them.

[Current capabilities](#capability-inventory) · [Document and planning flows](#what-already-works) · [Extension limits](#where-extension-is-still-difficult) · [Target architecture](#target-architecture) · [Implementation backlog](#implementation-backlog) · [Extension guide](#how-to-choose-an-extension) · [Regression checklist](#delivery-and-regression-checklist)

## Capability inventory

The [live registries](../backend/app/agent/capabilities/__init__.py) contain **47 distinct capability IDs across six workflows** at the current baseline. A capability may appear in several graphs. Sharing an ID alone does not guarantee identical dependencies, scope or execution behavior.

| Workflow | Registered IDs | Shared with Audit | Role |
| --- | ---: | ---: | --- |
| Audit | 37 | — | Engagement planning, analysis, tests, findings and reporting |
| Documents | 15 | 11 | Narrative readings, evidence processing, review and requirement registers |
| Analysis | 9 | 8 | Data preparation, analytics and summaries |
| Document tests | 3 | 0 | Standalone document test work |
| Skills | 1 | 0 | Run a named skill over supplied inputs |
| Risk assessment | 1 | 0 | Revise an annual risk assessment |

| Layer | Reuse today | Cost of extending it |
| --- | --- | --- |
| Scheduling and execution | High | Supply readiness, work units and execution bindings. The runtime handles ordering, retries, review, durable state and recovery. |
| Document processing | High within registered workflows | Both hosts reuse execution code, but [documents_execution.py](../backend/app/agent/documents_execution.py) (~3.8k LOC) and [audit_execution.py](../backend/app/agent/audit_execution.py) (~3.9k LOC) still duplicate merge prep and partial-result glue. |
| APM and RCM | Shared runtime, specialized business rules | Templates control drafting instructions. Changing data structures, validation or update rules requires Python changes. |
| Workflow composition | Limited across graphs | Combining steps inside one run requires shared scope, budget, routing and dispatch wiring. Sequential chaining already works through the steering loop. |
| Artifacts | Partial | The code declares 27 artifact kinds and 23 file types. A new durable type can require changes across storage, hashing, indexing, review and APIs. |
| Auditor-defined tasks | Good for bounded requests | Skills run in Audit over supported input modes. Missing prerequisites require separate preparation. |

The [capability contract](../backend/app/agent/workflow.py), [scheduler](../backend/app/agent/runtime/workflow_runner.py) and [unit pipeline](../backend/app/agent/runtime/unit_pipeline.py) separate model work from deterministic commits. [Architecture tests](../backend/tests/test_agent_final_boundaries.py) protect this boundary. Preserve it as new workflows and recipes are added.

## What already works

Annual Plan (`audit_plan`) and engagement planning inside Audit (`audit`) are distinct. The Audit Planning Memorandum (APM) and Risk and Control Matrix (RCM) belong to the engagement.

| Entry point | Baseline behavior |
| --- | --- |
| Audit → Documents | The `audit_engagement` profile handles narrative material. The full workflow also handles transaction evidence, classification and schema induction. |
| Annual Plan → Documents | The `annual_planning` profile handles policies, regulations, minutes and background material. The workflow requests `documents.analysis_generated` and reports skipped transaction evidence. |
| Audit → APM | Planning context depends on imported sources and document readings. It can use bounded summaries, abstracts, retrieved notes and excerpts. |
| Audit → RCM | Drafting a new matrix depends on the APM, cycle design, categorization and classification. An imported matrix can exist without an APM. Cycle design also depends on evidence schemas. |
| Annual Plan → Revise risk | `risk.revised` reads methodology, units, drivers, instructions and bounded pages from attached documents. It does not yet consume the structured planning reading. |
| Skills | `single`, `script` and `over_notes` modes exist. An `over_notes` skill needs existing section notes and a supported field selection. |
| Document Q&A | Has its own page retrieval path. Exact source retrieval remains important even when summaries exist. |

The two reading profiles share extraction, transcription, citation binding, coverage, persistence and review. Plan has dedicated text, visual, group-merge and reduction workers. Short documents can commit from one section without a reduction call. Currentness accounts for profile version. A refreshed candidate can coexist with an active reading. Each document supports one active reading and one pending candidate.

See the [document graph](../backend/app/agent/workflows/documents.py), [Audit graph](../backend/app/agent/workflows/audit.py), [Plan workers](../backend/app/agent/workers/plan_documents.py), [reading storage](../backend/app/document_analysis.py) and [risk context](../backend/app/agent/context/risk_scope.py).

### How document analysis feeds engagement planning

Arrows show key prerequisites in the Audit graph. Scope and readiness determine which units run. The Annual Plan reading uses the narrative path through the generated reading and stops there.

```mermaid
flowchart LR
    D[Document text and transcription] --> C[Categorization]
    D --> O[Outline]
    O --> N[Section notes]
    C --> N
    N --> M[Merge and generate reading]
    M --> P[Planning context]
    I[Imported sources] --> P
    P --> A[APM]
    C --> E[Segment and classify evidence]
    E --> S[Read evidence and freeze schemas]
    S --> Y[Cycle design]
    I --> Y
    E --> Y
    A --> Y
    A --> R[Draft RCM]
    Y --> R
    C --> R
    E --> R
```

- **Documents** share [execution bindings](../backend/app/agent/audit_execution.py) between the standalone workflow and Audit. Explicit document IDs take priority over caller defaults. An APM can use narrative analysis without generating evidence schemas.
- **APM** uses [one drafting unit](../backend/app/agent/capabilities/planning.py#L146) over planning context. The [executor](../backend/app/agent/executors/planning.py#L117) protects auditor edits and the workspace stores the memorandum in `Planning/APM.md`.
- **RCM** [expands work by matrix](../backend/app/agent/capabilities/planning.py#L428). Its [executor](../backend/app/agent/executors/planning.py#L1143) preserves row identity, prior decisions and relationships. The [criteria interface](../backend/app/criteria.py) already lets matrix rows and register items serve a shared role. Use that pattern where another consumer needs criteria.

### What changed after the original review

At `115c438`, Plan shared inventory, extraction and search, but its UI hid analysis and routing rejected direct requests. The original controlled check used the same short, pre-categorized text policy in temporary workspaces and a fake model. The test override changed route selection in memory only.

| Historical case at `115c438` | New model calls | Result |
| --- | ---: | --- |
| Audit command | 1 | Reading saved |
| Plan command | 0 | Unsupported route, no reading |
| Plan with test-only routing to `documents.analysis_generated` | 1 | Reading saved through the shared pipeline |
| Repeat of the same narrow Plan request | 0 | Existing reading reused |

The original review recorded 229 passing focused backend tests. These figures describe the earlier experiment. Two later changes shipped the first recommendation.

- [x] **`0097b20` enabled Annual Plan analysis.** The narrow public goal reaches the normal document workflow. Discovery now filters operations by workspace. The earlier discrepancy in which Plan advertised twelve document outcomes is resolved.
- [x] **`56bc995` separated reading profiles.** Plan now produces cited developments, uncertainties and conditional exposures. Audit retains its engagement perspective. The [workflow tests](../backend/tests/test_workflow_documents.py#L4010) cover reuse, review, evidence exclusion, grouping, images and unsupported citations. The [FM Plan example](#fm-plan-acceptance-scenario) provides a real source for the next milestone.

## Where extension is still difficult

| Constraint | Evidence at `56bc995` | Roadmap response |
| --- | --- | --- |
| Consumers assemble document context differently | APM retrieves readings and excerpts via [adapters.py](../backend/app/agent/context/adapters.py). Risk revision still uses raw attachment pages via [risk_scope.py](../backend/app/agent/context/risk_scope.py). | [1. Shared document intelligence](#1-shared-document-intelligence) and [2. Risk integration](#2-annual-plan-risk-integration) |
| Target vs. output conflation blocks clean discovery | [File types](../backend/app/file_types.py#L364) record 16 `PRODUCES_MISMATCHES` because `Capability.produces` is overloaded for both action targets ([operations.py](../backend/app/agent/operations.py#L64)) and file outputs. | [3. Public goal registry](#3-public-goal-registry) (split `targets` vs `outputs` first) |
| Availability rules span several entry points | [Operations](../backend/app/agent/operations.py), [routing](../backend/app/agent/routing.py), commands, tool schemas and the UI all participate in discovery. | [3. Public goal registry](#3-public-goal-registry) |
| Monolithic glue modules resist clean extension | [adapters.py](../backend/app/agent/context/adapters.py) (5,928 LOC), [audit_execution.py](../backend/app/agent/audit_execution.py) (3,927 LOC), [documents_execution.py](../backend/app/agent/documents_execution.py) (3,825 LOC), [capabilities/documents.py](../backend/app/agent/capabilities/documents.py) (3,173 LOC) and [document_analysis.py](../backend/app/document_analysis.py) (2,430 LOC) concentrate domain coupling. | Decompose modules incrementally inside [1](#1-shared-document-intelligence), [4](#4-analysis-profile-registry) and [5a](#5a-workflow-registration-and-glue-decomposition) |
| Cross-workflow runs lack shared recipes and handoff rules | The steering loop can chain runs, but untyped `scope: dict` contracts and candidate-acceptance pauses make single-run multi-workflow recipes ad hoc. | [5. Loop-driven orchestration and static recipes](#5-loop-driven-orchestration-and-static-recipes) |
| Adding a durable type touches several modules | [Kind declarations](../backend/app/artifact_kinds.py), [workspace persistence](../backend/app/workspaces.py), [material hashes](../backend/app/artifact_hashes.py) and [the index](../backend/app/agent/artifact_index.py) handle individual types. | [6. Extensible skills](#6-extensible-skills) and [7. Artifact providers](#7-reusable-artifact-providers) |

### Current routing examples

The [resolver](../backend/app/agent/capabilities/__init__.py#L482) selects the smallest registered workflow containing every requested outcome. These lookups test graph membership. Workspace policy independently decides whether a request is allowed.

| Requested together | Selected workflow |
| --- | --- |
| `documents.analysis_generated` | `documents_workflow_v1` |
| Reading and `planning.apm_ready` | `audit_workflow_v3` |
| Reading and `skills.ran` | No single matching graph |
| Reading and `risk.revised` | No single matching graph |

This distinction lets [item 2](#2-annual-plan-risk-integration) ship immediately on top of [item 1](#1-shared-document-intelligence): risk revision consumes an existing reading through a context provider. Where a reading is missing, the steering loop can already run `documents.analysis_generated` and then `risk.revised` (or pause for candidate acceptance); only recurring multi-step flows that genuinely need a single resumable run ID need a static recipe in [item 5b](#5b-static-recipes-and-explicit-handoff-contracts).

## Target architecture

Keep the conceptual surface small so neither developers nor the steering loop have to choose across overlapping namespaces. Collapse **goal templates**, **public workflow goals**, and **named recipes** into a single **Goal** abstraction, and expose strictly **two** execution surfaces to the agent: immediate **Actions** and scheduled **Goals** (with skills invoked through the skill goal).

```mermaid
flowchart TD
    UI[Explicit UI and API requests] --> G[Public goal registry]
    Prompt[User prompt] --> Loop[Steering loop: inspect, preview, chain runs]
    Loop --> Act[Immediate actions]
    Loop --> G
    G --> W[Registered workflows and static recipes]
    W --> K[Capability registry]
    K --> D[Document intelligence]
    K --> A[Data analytics]
    K --> R[Risk assessment]
    K --> P[Planning]
    K --> T[Testing and reporting]
    K --> S[Skills]
    Profiles[Reading profiles] --> D
    D & A & R & P & T & S --> X[Shared execution runtime]
    X --> B[Bounded context and model gateway]
    X --> V[Validation and approvals]
    X --> H[Provenance, caching and recovery]
    X --> F[Artifact persistence and providers]
```

| Concept | Responsibility | Example |
| --- | --- | --- |
| Steering loop | Interprets a prompt, inspects state, chooses actions or goals, previews runs, chains follow-up runs and evaluates receipts | Answer a planning question without revising scores |
| Action | Immediate, deterministic, receipted change to a target or workspace | Save a note to Documents; edit exact passage |
| Goal | Public, workspace-scoped task backed by one capability or a static recipe; replaces separate goal templates and ad-hoc outcome lists | Analyse selected documents; prepare notes then run a skill |
| Capability | Internal or public unit of scheduled work with explicit targets, outputs, dependencies, readiness, units and execution binding | Generate a cited reading |
| Execution unit | Schedules one portion of a capability | Read one section |
| Profile | Defines reading perspective, typed fields, workers, validation and rendering | `annual_planning` |
| Context provider | Selects, bounds and pairs cited evidence for a consumer | Planning reading plus supporting source excerpts for a risk driver |
| Artifact provider | Owns persistence, identity, validation, review and projection conventions | Requirement register |

Split a capability only when another task can reuse its result, when it needs independent validation or approval, or when caching it saves meaningful work. Keep formatting helpers and chunk scheduling internal. A capability may be deterministic and require no model call.

## Implementation backlog

**Start with [item 1](#1-shared-document-intelligence) and [item 2](#2-annual-plan-risk-integration).** Items 1–4 form the P1 milestone: ship a clean document-context provider with read-side profile descriptors, wire it into Annual Plan risk revision with source-grounded validation, unify public goal discovery (after splitting targets from outputs), and consolidate write-side reading profiles while decomposing `documents_execution.py`.

Items 8 and 9 are explicitly **gated on concrete demand** rather than scheduled speculatively. Effort estimates are relative and assume the existing runtime stays in place. Mark an item complete after its acceptance checks pass.

| Done | Item | Priority | Effort | Depends on | First useful result |
| --- | --- | --- | --- | --- | --- |
| [ ] | [1. Shared document intelligence](#1-shared-document-intelligence) | P1 | Medium | Existing readings | Any authorized consumer requests cited material and paired excerpts via read-side profile descriptors without generating it |
| [ ] | [2. Annual Plan risk integration](#2-annual-plan-risk-integration) | P1 | Medium | 1 | Risk revision consumes the SBP reading and validates figures against cited source passages |
| [ ] | [3. Public goal registry](#3-public-goal-registry) | P1 | Medium | Target/output split | UI, chat, API and agent tools agree on available goals and actions without `PRODUCES_MISMATCHES` workarounds |
| [ ] | [4. Analysis profile registry](#4-analysis-profile-registry) | P1 | Medium | 1 (read descriptors) | A third perspective can be registered without editing execution glue; `documents_execution.py` begins splitting |
| [ ] | [5. Loop-driven orchestration and static recipes](#5-loop-driven-orchestration-and-static-recipes) | P2 | Medium–High | 3 | Steering loop orchestrates multi-step prompts over two clean surfaces; one static recipe prepares notes and runs a skill |
| [ ] | [6. Extensible skills](#6-extensible-skills) | P2 | Medium | 1, 3, 4 | Auditors extract profile-typed fields into reusable files, including bounded Annual Plan extractions |
| [ ] | [7. Reusable artifact providers](#7-reusable-artifact-providers) | P2 | High | 3 (target/output split) | New register-style deliverables reuse storage, review and provenance conventions incrementally |
| [ ] | [8. Smaller planning capabilities](#8-smaller-planning-capabilities) | P3 (Gated) | High | Two concrete consumers | Deferred until a second consumer needs an independent planning result without harming APM/RCM coherence |
| [ ] | [9. Workspace definitions](#9-workspace-definitions) | P3 (Gated) | Medium | A 3rd workspace kind | Deferred until a third workspace kind is committed; avoids premature abstraction over `n = 2` |

Multiple simultaneous readings per document remain a separate follow-up to item 4 and are unnecessary for the P1 milestone.

## 1. Shared document intelligence

**First increment.** Add a read-only provider in its **own focused module** (for example `backend/app/agent/context/document_intelligence.py`) rather than appending to the 5,928-line [adapters.py](../backend/app/agent/context/adapters.py). Reuse [document context](../backend/app/document_context.py), [search](../backend/app/document_search.py) and the existing [resolver](../backend/app/agent/context/resolver.py). Start with one named document, then support a bounded selection.

Define a lightweight **read-side profile descriptor** here (profile ID, version, exposed field names, citation extraction, Markdown/structured projection) for `audit_engagement` and `annual_planning` so consumers never introduce `if profile == ...` branching that item 4 would immediately rewrite.

The following YAML illustrates a consumer contract. All YAML in this document is design notation; the implementation should use typed Python declarations.

```yaml
consumer: risk.revised
document_context:
  profile: annual_planning
  selection: attached_documents
  include:
    - executive_summary
    - developments
    - outlook
    - uncertainties
    - risk_drivers
    - supporting_excerpts
  fallback: raw_pages
  prepare_missing: false
```

The caller specifies permitted document IDs, profile, requested fields, budget and fallback. The provider returns selected material, source and reading identities, profile version, citation IDs and pages, review state, coverage, omissions and reasons for fallback. Keep source quotations, model interpretations and human edits structurally separate.

**Citation-pairing invariant.** Never supply a derived claim containing cited figures while silently dropping its supporting source excerpt under budget pressure. Either bundle each included reading item atomically with its cited source passages, or expose the full resolved citation-passage map for downstream validators (see [item 2](#2-annual-plan-risk-integration)) so budget truncation cannot cause valid figures to fail source verification.

| State | Proposed default for downstream use |
| --- | --- |
| Current active reading | Supply requested fields and paired supporting excerpts. Include review state. Allow a consumer to require reviewed material. |
| New candidate awaiting acceptance | Continue using the compatible active reading. If none exists, follow the fallback policy. Candidate availability may satisfy generation readiness without authorizing downstream use. |
| Human-edited summary or notes | Use the effective edited text. Never restore superseded structured claims from the original generated object. Retrieve source passages if structured fields are unavailable. |
| Missing, stale or incompatible reading | Use allowed excerpts or raw pages, or report missing input. Generating a replacement requires an explicit preparation step. |
| Partial coverage or budget truncation | State what was supplied and omitted. Block consumers requiring complete coverage. |
| No applicable exposure | Return an empty list. A neutral message must never count as an observation. |

**Acceptance checks**

- [ ] A read request makes no generation calls and changes no readings, reviews or assessments.
- [ ] Read-side field selection goes through the profile descriptor rather than consumer-side profile `if/elif` branches.
- [ ] The same source can supply a short summary to one consumer and cited details to another. Neither receives unrelated documents.
- [ ] Tests cover each state above, citation-pairing under tight budgets, moved citations, visual evidence, missing pages and bounded inputs.
- [ ] Existing APM, RCM and Q&A paths remain unchanged until each consumer has a parity test.

## 2. Annual Plan risk integration

Use item 1 in [risk scope](../backend/app/agent/context/risk_scope.py). Retain the [risk worker](../backend/app/agent/workers/risk_revision.py), [approval and execution flow](../backend/app/agent/risk_execution.py) and deterministic assessment calculations.

```mermaid
flowchart LR
    A[Selected documents] --> B[Get current readings and paired source excerpts]
    B --> C[Identify possible drivers]
    C --> D[Map to in-scope units]
    D --> E[Project proposed changes]
    E --> F[Review under existing approval policy]
    F --> G[Commit authorized changes]
```

1. Supply only explicitly attached documents. Keep existing raw-page behavior available when a suitable reading is unavailable.
2. **Separate source evidence from generated analysis in the context manifest.** The current validator in [risk_revision.py](../backend/app/agent/workers/risk_revision.py#L292) collects `numbers_in` across document text. Adding generated prose to that collection would let a model-generated number validate itself.
3. **Avoid truncation-induced false rejections.** Validate indicator figures strictly against cited source passages (or explicit user instruction), and ensure every reading item supplied to the model carries its cited source passages—or validate against the resolved source passages on disk for the reading's citations—so budget trimming never rejects a figure the model legitimately read.
4. Require attached source IDs for new drivers and keep links to the particular excerpts that support each proposal.
5. Treat potential exposure as a hypothesis. Check relevance against the actual universe, methodology and instructions. Preserve omitted-unit reporting, preview calculations, approval mode, conflict checks and atomic commits.
6. Include the consumed reading version, effective edits and source hashes in dependencies. Recheck before committing a proposal if inputs have changed.

### FM Plan acceptance scenario

Use a fixture or disposable copy of **FM Plan → PR-10-August-2026-1**, the SBP release dated 10 August 2026. The reference refresh produced 12 cited passages and three implications. Use those counts to identify the saved example; future generations may phrase or group points differently.

| Source signal | Planning question to preserve |
| --- | --- |
| Energy, freight and insurance costs and supply disruptions | Which activities depend on imported inputs or shipping routes, and how material is the exposure? |
| El Niño and flooding | Which facilities, suppliers or routes could be interrupted? |
| Delays to structural reforms | Which plans depend on export growth or productivity assumptions? |

- [ ] With only a pending replacement and a stale active reading, verify fallback and no silent acceptance. Accept the candidate in the fixture and repeat.
- [ ] A revision can use all three implications with source links and zero repeated document-analysis calls. Risk revision itself may still require a model call.
- [ ] Reject an indicator figure present only in generated prose, while accepting every valid figure backed by a cited source passage even under tight context budgets. Preserve dates, ranges, units and forecast qualifications.
- [ ] Without a methodology or eligible units, report missing inputs. Use a separate seeded fixture for the complete revision test.
- [ ] Reading a document alone changes no drivers, scores or assessments. Rejecting a proposal in permission mode leaves the assessment unchanged.

## 3. Public goal registry

**Prerequisite: split `targets` from `outputs` on `Capability`.** Today [operations.py](../backend/app/agent/operations.py#L64) checks `wanted in capability.produces`, which forces `Capability.produces` to serve both as action target discovery and as file-output declaration—producing the 16 `PRODUCES_MISMATCHES` in [file_types.py](../backend/app/file_types.py#L364). Separating `target_kinds` (what a user acts on) from `output_kinds` (what a capability writes) is a small, localized change that should land **before** building the goal registry so the new registry does not codify those mismatches.

Once targets and outputs are distinct, consolidate goal policy across [capabilities](../backend/app/agent/capabilities/__init__.py), [operations](../backend/app/agent/operations.py), [routing](../backend/app/agent/routing.py) (`GOAL_TEMPLATES`), [commands](../backend/app/agent/commands.py), [file operations](../backend/app/agent/file_graph.py), [agent tools](../backend/app/agent/loop_tools.py), [API routes](../backend/app/routes/document_routes.py) and UI availability into **one Public Goal Registry**.

```yaml
id: analyze_documents
label: Analyse documents
description: Read narrative documents and produce cited structured readings
use_when:
  - Summarize or extract structured insights from policies, regulations, or reports
avoid_when:
  - The user only wants to answer a narrow question from an existing reading
inputs: [document_ids]
workspaces:
  audit:
    profile: audit_engagement
    outcomes: FULL_DOCUMENT_OUTCOMES
    actions: [analyze, refresh, revise_vocabulary]
  audit_plan:
    profile: annual_planning
    outcomes: NARRATIVE_OUTCOMES
    actions: [analyze, refresh]
options: [full_visual_coverage]
```

- Resolve named outcome sets from [documents.py](../backend/app/agent/workflows/documents.py): Audit includes `documents.schemas_stamped`; Plan requests only `documents.analysis_generated` and its prerequisites.
- Fold `GOAL_TEMPLATES` from [routing.py](../backend/app/agent/routing.py#L94) into this same registry so there is no separate template catalog.
- Keep review and sign-off as distinct user actions. Enforce workspace, targets, action, resolved dependencies and write scope server-side, and expose allowed actions, labels and reasons for unavailability to the frontend.
- Include concise machine-readable discovery metadata (`description`, `use_when`, `avoid_when`, `effects`) on goals/capabilities here so the steering loop reads from the exact same source of truth as validation.

**Acceptance checks**

- [ ] `Capability` distinguishes `target_kinds` from `output_kinds`, eliminating target-conflation entries from `PRODUCES_MISMATCHES`.
- [ ] API, slash command, file action, preview, steering loop and UI produce the same goal and scope for the same request.
- [ ] Plan cannot request APM, RCM, evidence-schema generation or register writes through document analysis. Mixed unauthorized requests fail closed before scheduling work.
- [ ] Internal prerequisites stay private unless separately exposed. Existing Audit actions and approval behavior remain available.

## 4. Analysis profile registry

The write-side profile decision currently spans [document analysis](../backend/app/document_analysis.py) (2,430 LOC), [documents execution](../backend/app/agent/documents_execution.py) (3,825 LOC), [workers](../backend/app/agent/workers/plan_documents.py), [persistence](../backend/app/agent/executors/documents.py), search and the [reader](../frontend/src/components/DocumentsTab.vue). Because touching all six layers while preserving cache/hash equivalence is non-trivial, treat this as a **Medium** effort and use the migration to pull profile-specific execution hooks out of `documents_execution.py` into focused per-profile modules.

Extend the read-side descriptor from [item 1](#1-shared-document-intelligence) into a full profile registration carrying ID, version, supported categories and modalities, stage workers, output schema, validators, Markdown rendering, search projection and reader labels. Keep workspace defaults separate from the profile definition; preserve the independent `standard` and `structured` capture modes.

| Profile | Information to extract | Status |
| --- | --- | --- |
| `audit_engagement` | Requirements, governance, controls and audit observations | Existing |
| `annual_planning` | Developments, forecasts, indicators, uncertainties, possible exposures and planning questions | Existing |
| `regulatory_compliance` | Applicability, obligations and deadlines | Future example |
| `contract_review` | Commitments, liabilities, renewals and notice periods | Future example |
| `meeting_analysis` | Decisions, actions, owners and deadlines | Future example |
| `custom` | Fields from a validated user-defined schema | Future example |

**Acceptance checks**

- [ ] Move both existing profiles behind the registry without changing Audit prompts, workflow IDs or equivalent cache identities.
- [ ] Register a test profile without editing the core execution adapter. Exercise text, image, single-section, grouped and final reduction paths where supported.
- [ ] Reject mismatched workspace/profile combinations. A version change invalidates affected readings and section notes without disturbing other profiles.
- [ ] Legacy engagement readings remain usable in Audit. Legacy audit-oriented readings in Plan remain visible for comparison and require a compatible replacement.

**Later increment.** Support concurrent readings of the same document under different profiles (scoped pointers, section notes, overrides, sign-offs, search and invalidation by `(document_id, profile_id)`). Defer until a real user workflow requires two simultaneous active readings on one document.

## 5. Loop-driven orchestration and static recipes

Keep the orchestration design honest about what already works: [agent_loop.py](../backend/app/agent/agent_loop.py) already inspects artifacts, previews runs via `run_outcomes(plan_only=True)`, executes bounded workflows, and reconciles deterministic `run_account` receipts. Rather than building a general dynamic cross-graph DAG compiler upfront, deliver Level 3 behavior in three grounded steps: clean up workflow registration/glue, prove one or two **static recipes** where single-run resumption genuinely matters, and make the steering loop a reliable multi-step orchestrator over the unified Goal + Action catalog.

### 5a. Workflow registration and glue decomposition

The boilerplate in [workflow_dispatch.py](../backend/app/agent/workflow_dispatch.py) (62 LOC) is tiny; the real maintenance cost is duplicated unit wiring across [documents_execution.py](../backend/app/agent/documents_execution.py) (3,825 LOC) and [audit_execution.py](../backend/app/agent/audit_execution.py) (3,927 LOC).

Give each workflow one registration bundle (ID, graph, registry, scope normalizer, budget estimator, runner factory, projections) **and** extract the shared document execution bindings/hooks into a dedicated module used by both Documents and Audit. Migrate Documents first, comparing resolved plans, budgets, worker choices and receipts while preserving persisted IDs and equivalent hashes.

### 5b. Static recipes and explicit handoff contracts

Before writing any cross-workflow recipe, settle two runtime mechanics explicitly instead of hiding them behind YAML:

1. **Scope and inter-step handoff contract:** Today capabilities take an untyped `scope: dict` and read ambient workspace state (e.g., [AuditAnalysisGroup](../backend/app/agent/capabilities/__init__.py#L80) injecting `_legacy_analysis`, or [skills.py](../backend/app/agent/capabilities/skills.py#L125) parsing `skill:<name>` from `target_refs`). For static recipes, start with **normalized typed scope structs + ambient workspace state narrowed by explicit `target_refs`** (keeping full typed artifact-passing only if a concrete recipe cannot express its handoff through refs).
2. **Mid-run approval and candidate-acceptance pauses:** When step 1 writes a pending candidate that requires human acceptance before downstream consumption (e.g., a refreshed `annual_planning` reading before `risk.revised`), the recipe must **pause cleanly at the approval/acceptance boundary** rather than silently falling back to raw pages or auto-accepting the candidate.

**Prove static composition with one concrete recipe first:** in Audit, run a named `over_notes` skill over selected policies, explicitly preparing missing compatible section notes when needed while keeping ordinary `skills.ran` free of implicit preparation.

```yaml
id: run_skill_over_policy_notes
workspace: audit
inputs: [document_ids, skill_name, skill_version]
steps:
  - outcome: documents.analysis_chunks_ready
    scope: selected_documents
    policy: prepare_missing
  - outcome: skills.ran
    mode: over_notes
    scope: selected_documents
    requires: [current_section_notes]
    output: skill_output_file
```

Optionally follow with a second static recipe over the existing compliance chain (`documents.requirements_registered` → `documents.requirements_mapped` or `documents.checklist_scoped`, plus an optional cited report step).

**Acceptance checks (5a–5b)**

- [ ] Validate input kinds, supported workspaces, allowed writes, cycles, missing producers and scope before scheduling work.
- [ ] Distinguish reading an existing artifact, preparing missing work and explicitly refreshing it. A request to revise an artifact cannot silently regenerate it.
- [ ] Pin the resolved recipe graph, implementation versions, skill version and selected IDs. Resume from durable proposals and receipts without repeating completed calls or writes.
- [ ] Repeat an unchanged request with zero new model calls. Replace one policy and rerun only affected units and dependent outputs.
- [ ] Mid-run approval or candidate-acceptance gates pause and resume deterministically without silent fallback or auto-acceptance.

### 5c. Agent-driven orchestration over the steering loop

**User experience.** A person asks for a result without naming a workflow, capability ID or step order. The steering loop answers directly from available material, invokes an immediate action, runs a tested static recipe, or chains bounded goals sequentially—checking real receipts and coverage after each step before deciding whether another step is needed.

**Explicit non-goal:** Do not ask the model to author arbitrary cross-workflow DAGs upfront for the scheduler to compile. Open-ended tasks (like discovering contracts, checking which ones have missing/ambiguous dates, and then deciding how to filter or report them) work better as **inspect → run bounded goal → verify receipt → next step** inside the steering loop, with static recipes handling recurring multi-step chains that need a single resumable run.

```mermaid
flowchart TD
    A[Understand intent and requested deliverable] --> B[Inspect workspace, scope and existing artifacts]
    B --> C[Discover allowed Actions and Goals from unified registry]
    C --> D[Answer directly, pick a Goal/Recipe, or propose a bounded multi-step sequence]
    D --> E[Backend validates and previews next step via plan_only]
    E -->|Missing input or ambiguous scope| F[Explain blocker or ask one focused question]
    E -->|Valid| G[Execute with existing approvals, budgets and limits]
    G --> H[Reconcile receipts, coverage and evidence]
    H -->|Identified gap within scope and budget| C
    H -->|Objective met| I[Deliver results and cite sources]
    H -->|Blocked or budget exhausted| J[Report partial results and remaining gaps]
```

| Level | Behavior | Status / Target |
| --- | --- | --- |
| 1 | Execute a predefined workflow from a command or button | Supported |
| 2 | Select available tools, workflows and outcomes from a prompt | Supported within registered workflows |
| 3 | Orchestrate across capabilities via the steering loop (unified Goal + Action catalog, receipt-driven chaining, static recipes) | **Primary target** |
| 4 | Draft a bounded skill when the catalog lacks a suitable operation | Partially supported via [skills.py](../backend/app/skills.py); integrate cleanly with Goal discovery |
| 5 | Promote a recurring pattern to a versioned static recipe | Developer/review-gated; never auto-published by the model |

#### Decision ownership

| Decision | Owner |
| --- | --- |
| Interpret intent, choose Actions or Goals, decide follow-up steps | Steering loop |
| Resolve prerequisites, validate targets/scopes and determine reuse | Backend resolver |
| Enforce workspace scope, budgets, permissions, approval gates and locks | Backend runtime |
| Calculate dates, figures, overlaps and projected scores | Deterministic local code and Polars (`script` skills or bounded read tools) |
| Validate citations and outputs, persist changes and record provenance | Validators and executors |
| Evaluate whether the deliverable answers the prompt | Steering loop using receipts, coverage and evidence |
| Make professional judgments, sign off and resolve reserved decisions | Auditor |

#### Prompt-based acceptance scenarios

Use these scenarios as a **frozen prompt-to-plan evaluation suite** (15–20 golden prompts checked against expected goals, targets, and forbidden writes) so edits to `use_when`/`avoid_when` catalog text cannot silently regress unrelated prompts.

- **Annual Plan — recommendations only:** *"Review the latest SBP monetary policy report and identify which business units may require increased audit attention."* Resolve the latest applicable release, reuse its active reading or retrieve cited passages, inspect the audit universe and assessments, and recommend units—with **zero** `risk.revised` writes. If only the FM Plan release is present or the universe is missing, disclose those limits without inventing units.
- **Audit — procurement program:** *"Review procurement policies, identify control weaknesses and prepare an audit program."* Scope selected policies, reuse or prepare readings, extract requirements, reuse a relevant approved matrix where present, preserve manual rows/tests, and leave execution and sign-off separate.
- **New task — contract expiry register:** *"Review all vendor contracts and prepare a register of contracts expiring within 90 days."* Discover contracts, extract cited expiry dates/renewal terms via an available profile or accepted skill, validate and filter dates locally in Polars (recording as-of date, window, missing/ambiguous dates separately), and save a reviewable register—proposing a bounded skill if no suitable extractor exists. Keep provenance explicit: use a durable `script` skill (not throwaway `run_python`) when writing durable outputs.

**Acceptance checks (5c)**

- [ ] **Two-surface catalog:** The steering loop discovers only **Actions** and **Goals** (including static recipes and skills), generated from the [item 3](#3-public-goal-registry) registry. Adding a new eligible goal makes it discoverable without editing prompt routing branches.
- [ ] **Frozen eval suite:** At least 15 prompt-to-plan test cases (including near-matches and read-only vs. write-intent pairs) run deterministically in CI and catch regressions in goal selection or forbidden writes.
- [ ] **Chained execution and recovery:** Demonstrate the loop chaining `documents.analysis_chunks_ready` → `skills.ran` (and running the 5b static recipe directly), stopping on missing required fields, rejecting unknown IDs or cross-workspace refs, bounding retries on repeated plans without progress, and preserving completed work across approval pauses.
- [ ] **Preserve explicit workflows:** Direct commands and established APM, RCM and risk workflows remain independently runnable.

## 6. Extensible skills

Extend [skill definitions](../backend/app/skills.py), [skill workflow](../backend/app/agent/workflows/skills.py) and [free files](../backend/app/free_files.py) using the profile descriptors from [item 1](#1-shared-document-intelligence) and [item 4](#4-analysis-profile-registry).

1. Let each profile expose a typed set of fields that `over_notes` skills may request. Retain existing field names for older Audit skills.
2. Validate field names, accepted skill version, supported input kinds and output schema before running. Distinguish an empty field from unavailable input.
3. Add one bounded Annual Plan task—such as extracting published economic indicators and forecast horizons into a cited file—enabled explicitly through the Goal registry.
4. Retain local sandbox execution for `script` mode, bounded model context, output provenance, coverage reporting and human acceptance of drafted skills.

**Acceptance checks**

- [ ] An auditor can add a bounded extraction using a skill definition, instructions and output schema without editing an executor.
- [ ] A skill cannot request fields absent from its profile, widen row permissions, or write risk assessments through a file-output task.
- [ ] A partial run reports supplied and withheld material. Changes to consumed notes or the skill version invalidate dependent results.

## 7. Reusable artifact providers

Build incrementally on [artifact kinds](../backend/app/artifact_kinds.py), [file types](../backend/app/file_types.py), [engagement files](../backend/app/engagement_files.py), [provenance](../backend/app/artifact_provenance.py) and [sign-off](../backend/app/sign_off.py). Avoid a big-bang rewrite: start by adapting one read-only projection, then migrate one register-style write path with compatibility tests.

| Structure | Example deliverables | Existing starting point |
| --- | --- | --- |
| Markdown document | Research note, executive summary, memorandum | Working files and Markdown rendering |
| Structured register | Obligations, checklist, action tracker | Requirement registers |
| Matrix | RCM, responsibility matrix, gap assessment | Matrix and register files |
| Assessment | Risk rating, maturity assessment | Annual Plan methodology and assessment records |
| Evidence collection | Supporting documents and test records | Document inventory and evidence references |
| Report | Audit, compliance or board report | Report drafting and export |

Each provider declares identity, storage, validation, material hash, parents, indexing, review, viewer, editing, generation and export support while preserving domain invariants (RCM matrix membership, cycle relationships, test references, content-bound sign-offs, and the [live APM reference](../backend/app/artifact_kinds.py#L425)).

Keep **target** (what the user acts on), **input** (what a capability consumes for freshness) and **output** (what it writes) strictly separate—building directly on the split introduced in [item 3](#3-public-goal-registry).

**Acceptance checks**

- [ ] Existing refs, file locations, hashes, links, export formats and review decisions survive migration.
- [ ] Reconcile remaining `PRODUCES_MISMATCHES` one entry at a time. Preserve explicit ordering and approval exceptions in `GRAPH_MISFITS` until equivalents exist.
- [ ] A new register-style deliverable reuses an existing provider. Add a dedicated artifact kind only for an independent lifecycle or validation requirement.

## 8. Smaller planning capabilities

**P3 — Gated.** Do not split [planning capabilities](../backend/app/agent/capabilities/planning.py) or [Audit dependencies](../backend/app/agent/workflows/audit.py) speculatively. APM and RCM drafting are deeply domain-specific to Audit; splitting APM into many micro-capabilities ("understand business", "identify processes", "propose scope", etc.) risks worse cross-section coherence, higher latency and more model turns for little real reuse.

Only extract an individual planning sub-result (for example, a cited risk-identification output) **after** two concrete consumers are committed and each consumer's validation rules are specified.

- Keep scores, approved controls, matrix scope and conclusions owned by their domain (APM, RCM or Annual Plan).
- **Acceptance checks (when triggered):** Two real consumers reuse the validated result within their own context limits without regressing latency, turn count, or coverage; manual rows, test links, review state, live APM reference and report provenance remain intact.

## 9. Workspace definitions

**P3 — Gated.** With only two workspace kinds today (`audit` and `audit_plan`), building a generic declarative workspace framework is premature generalization. Keep workspace policies centralized in the [item 3](#3-public-goal-registry) Goal registry for now, and extract declarative workspace definitions **only when a third workspace kind is committed**.

```yaml
kind: audit_plan
default_reading_profile: annual_planning
goals: [analyze_documents, risk_revision]
document_categories: [regulation, policy, minutes, background]
```

**Acceptance checks (when triggered):** A third workspace kind exposes existing goals with an approved profile without adding workspace branches to the runner or reader; unknown kinds, unsupported goals and unauthorized chains fail closed; Audit and Annual Plan retain existing navigation, identity, permissions and review behavior.

## How to choose an extension

Start with the lightest mechanism that fits: an existing action, skill or ordinary file. Add a capability when work needs domain validation, independent reuse or controlled writes. Add a static recipe when a recurring multi-step chain genuinely requires a single resumable run. Add an artifact kind only when existing providers cannot represent its lifecycle.

| Need | Start with |
| --- | --- |
| Fulfill an unfamiliar prompt using available operations | Steering loop orchestration over Actions and Goals ([item 5c](#5c-agent-driven-orchestration-over-the-steering-loop)) |
| View the same document from another perspective | Reading profile ([item 4](#4-analysis-profile-registry)) |
| Ask a bounded question or extract deadlines into a file | Skill ([item 6](#6-extensible-skills)) |
| Save a research note into Documents | [Save to Documents](../backend/app/agent/actions_documents.py), a targeted action available in both workspace kinds |
| Extract obligations and build a checklist | Existing document analysis and requirement-register capabilities in Audit |
| Recurring multi-step flow that needs one resumable run ID | Static recipe ([item 5b](#5b-static-recipes-and-explicit-handoff-contracts)) |
| Reuse a result that needs its own validation, retry or cache | Capability |
| Track ownership, deadlines, status and closure | Register, then a dedicated artifact provider if its lifecycle requires one |
| Package approved goals for a 3rd business context | Workspace definition ([item 9](#9-workspace-definitions)) |

## Delivery and regression checklist

Apply these checks to each increment. Keep changes small enough to revert independently, and decompose oversized glue modules as you touch them.

- [ ] Record the current behavior and a failing example before changing a boundary. Compare Audit and Plan on the same narrative source.
- [ ] Run tabular computations locally in Polars. Preserve the existing context permissions, caps and withheld counts. Reuse the resolver for every new model input.
- [ ] Keep model workers separate from persistence. Guard commits with workspace revisions and parent hashes. Preserve provenance, review decisions, retry limits and replay.
- [ ] Test empty input, partial input, stale material, a pending candidate, human edits, budget-truncated citations, unauthorized requests and interruption during approval where applicable.
- [ ] Keep a compatible path for existing workspaces and persisted runs. Any incompatible change needs a versioned migration and explicit recovery behavior.
- [ ] Update the relevant architecture notes and mark completed items here with their tests and commit.

### Where to verify changes

| Boundary | Existing tests to extend |
| --- | --- |
| Profiles, section notes and citation anchoring | [Document workflow](../backend/tests/test_workflow_documents.py), [section notes](../backend/tests/test_document_section_notes.py), [search](../backend/tests/test_document_analysis_search.py), [frozen worker proposals](../backend/tests/test_agent_worker_frozen_proposals.py) |
| Annual Plan and risk revision | [Workspace policy](../backend/tests/test_plan_workspace_kind.py), [assistant](../backend/tests/test_plan_assistant_agent.py), [model](../backend/tests/test_plan_phase3_model.py), [review](../backend/tests/test_plan_phase35_review.py) |
| Discovery, scheduling and composition | [Routing](../backend/tests/test_agent_routing.py), [composition](../backend/tests/test_agent_capability_composition.py), [architecture boundaries](../backend/tests/test_agent_final_boundaries.py) |
| Artifacts, skills and planning | [Kinds](../backend/tests/test_artifact_kinds.py), [file types](../backend/tests/test_file_types.py), [file graph](../backend/tests/test_file_graph.py), [skills over notes](../backend/tests/test_skill_over_notes.py), [RCM files](../backend/tests/test_rcm_files.py), [end-to-end Audit](../backend/tests/test_rcm_central_e2e.py) |
| Reader and source navigation | [Documents tab](../frontend/src/components/DocumentsTab.test.ts), [citation markers](../frontend/src/components/documents/citationMarkers.test.ts) |

Related references include the [current architecture](architecture.md), [workflow graph](audit-workflow-graph.md), [risk assessment design](risk-assessment-design.md) and [wider product roadmap](roadmap.md).

**Completion criterion.** A user can describe a new task in ordinary language and receive a verified result through the steering loop's Actions, Goals and static recipes—or a precise explanation of what is missing. A developer can add a static recipe or reading profile in one focused module with tests, without editing the scheduler, global routing or unrelated workers. An auditor can add a bounded extraction with a skill alone.
