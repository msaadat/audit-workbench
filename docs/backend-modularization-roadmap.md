# Backend capability review and modularization roadmap

**16 December 2026 · Current baseline `56bc995` · Original review `115c438`**

**Keep the existing execution engine.** Reuse is strongest inside a workflow. The main obstacle is combining capabilities across workflows while preserving scope, approvals and evidence. Annual Plan already shares document analysis with Audit. The next useful step is to let risk revision consume a cited planning reading without repeating the analysis.

**The primary target is [Level 3 orchestration](#5d-agent-driven-capability-orchestration).** A user describes a result in ordinary language, the agent selects suitable operations and the backend validates and executes the proposed plan. Recurring work can continue to use tested workflows. Keep the application as a local-first modular monolith.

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
| Document processing | High within registered workflows | Both hosts reuse execution code. They still wire some merge preparation and partial-result handling separately. |
| APM and RCM | Shared runtime, specialized business rules | Templates control drafting instructions. Changing data structures, validation or update rules requires Python changes. |
| Workflow composition | Limited across graphs | New combinations can require registration, scope, budget, routing and dispatch changes. |
| Artifacts | Partial | The code declares 27 artifact kinds and 23 file types. A new durable type can require changes across storage, hashing, indexing, review and APIs. |
| Auditor-defined tasks | Good for bounded requests | Skills run in Audit over supported input modes. Missing prerequisites require separate preparation. |

The [capability contract](../backend/app/agent/workflow.py), [scheduler](../backend/app/agent/runtime/workflow_runner.py) and [unit pipeline](../backend/app/agent/runtime/unit_pipeline.py) separate model work from deterministic commits. [Architecture tests](../backend/tests/test_agent_final_boundaries.py) protect this boundary. Preserve it as new workflows are added.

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
- **APM** uses [one drafting unit](../backend/app/agent/capabilities/planning.py#L146) over planning context. The [executor](../backend/app/agent/executors/planning.py#L117) protects auditor edits and the workspace stores the memorandum in `Planning/APM.md`. Named-section drafting is a potential reusable operation.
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
| Consumers assemble document context differently | APM can retrieve readings and excerpts. Risk revision still uses bounded attachment pages. | [1. Shared document intelligence](#1-shared-document-intelligence) and [3. Risk integration](#3-annual-plan-risk-integration) |
| Availability rules span several entry points | [Artifact operations](../backend/app/agent/operations.py), commands, routing, tool schemas and the UI still participate in discovery. Plan exposes `documents.analysis_generated` and `risk.revised`. Only the former targets a document. | [4. Public goal registry](#4-public-goal-registry) and [9. Workspace definitions](#9-workspace-definitions) |
| A single run must fit a registered graph | The agent can request successive runs. The scheduler lacks a shared dependency contract across those runs. | [5. Composable workflows](#5-composable-workflows) and [5d. Agent selection](#5d-agent-driven-capability-orchestration) |
| File targets and outputs are conflated | [File types](../backend/app/file_types.py#L340) record 16 output mismatches and three exceptional graph edges. A run-scoped assertion register, a partial approval gate and an ordering rule cannot all be derived from file inputs. | [6. Artifact providers](#6-reusable-artifact-providers) |
| Adding a durable type touches several modules | [Kind declarations](../backend/app/artifact_kinds.py), [workspace persistence](../backend/app/workspaces.py), [material hashes](../backend/app/artifact_hashes.py) and [the index](../backend/app/agent/artifact_index.py) handle individual types. | [6. Artifact providers](#6-reusable-artifact-providers) and [7. Skills](#7-extensible-skills) |

### Current routing examples

The [resolver](../backend/app/agent/capabilities/__init__.py) selects the smallest registered workflow containing every requested outcome. These lookups test graph membership. Workspace policy independently decides whether a request is allowed.

| Requested together | Selected workflow |
| --- | --- |
| `documents.analysis_generated` | `documents_workflow_v1` |
| Reading and `planning.apm_ready` | `audit_workflow_v3` |
| Reading and `skills.ran` | No single matching graph |
| Reading and `risk.revised` | No single matching graph |

This distinction lets [item 3](#3-annual-plan-risk-integration) ship before cross-workflow composition. A risk revision can consume an existing reading through a context provider. Generating a missing reading and then revising risk in one resumable run needs the composition work in item 5.

## Target architecture

```mermaid
flowchart TD
    UI[Explicit UI and API requests] --> G[Public goal registry]
    Prompt[User prompt] --> Agent[Agent selects goals and proposes steps]
    Agent --> G
    W[Workspace definitions] --> G
    G --> C[Validate and compose workflow]
    C --> K[Capability registry]
    K --> D[Document intelligence]
    K --> A[Data analytics]
    K --> R[Risk assessment]
    K --> P[Planning]
    K --> T[Testing and reporting]
    K --> S[Custom skills]
    Profiles[Reading profiles] --> D
    D & A & R & P & T & S --> X[Shared execution runtime]
    X --> B[Bounded context and model gateway]
    X --> V[Validation and approvals]
    X --> H[Provenance, caching and recovery]
    X --> F[Artifact providers]
```

| Concept | Responsibility | Example |
| --- | --- | --- |
| Workspace definition | Selects allowed goals, actions, profiles and limits | Annual Plan |
| Agent | Interprets the request, selects suitable operations and evaluates the result | Answer a planning question without revising scores |
| Goal | Describes a task a person can request | Analyse selected documents |
| Workflow or recipe | Connects dependencies, scopes, approval gates, partial coverage and completion rules | Prepare policy notes, then extract deadlines |
| Capability | Declares typed inputs and outputs, scope, readiness, units, context, execution binding and version | Generate a cited reading |
| Execution unit | Schedules one portion of a capability | Read one section |
| Profile | Defines the perspective, response contract and presentation | Annual planning |
| Context provider | Selects and bounds material for a consumer | Source excerpts supporting a risk driver |
| Artifact provider | Owns persistence, identity, validation, review and projection | Requirement register |

Split a capability when another task can reuse its result, when it needs independent validation or approval, or when caching it saves meaningful work. Keep formatting helpers and chunk scheduling internal. A capability may be deterministic and require no model call.

## Implementation backlog

**Start with [item 1](#1-shared-document-intelligence).** Items 1–4 form the first milestone. Start with one document, register the existing profiles, validate reuse in Annual Plan and align goal discovery across entry points. Items 5a–5c prove composition before the agent assembles plans in 5d. Other items can ship independently once their listed dependencies are met.

Effort estimates are relative and assume the existing runtime stays in place. Mark an item complete after its acceptance checks pass.

| Done | Item | Priority | Effort | Depends on | First useful result |
| --- | --- | --- | --- | --- | --- |
| [ ] | [1. Shared document intelligence](#1-shared-document-intelligence) | P1 | Medium | Existing readings | Any authorized consumer can request cited material without generating it |
| [ ] | [2. Analysis profile registry](#2-analysis-profile-registry) | P1 | Small | Existing profiles | A third perspective can be registered without editing the runner |
| [ ] | [3. Annual Plan risk integration](#3-annual-plan-risk-integration) | P1 | Medium | 1, existing Plan profile | Risk revision can use the SBP reading and check its sources |
| [ ] | [4. Public goal registry](#4-public-goal-registry) | P1 | Medium | Existing workflow policy | UI, chat, API and agent tools agree on available work |
| [ ] | [5. Composable workflows](#5-composable-workflows) | P2 | High | 4 | One request can prepare missing inputs and run a skill |
| [ ] | [5d. Agent-driven capability orchestration](#5d-agent-driven-capability-orchestration) | P2 | High | 4 for discovery, 5a–5c for execution | A prompt can produce a validated combination of existing capabilities without a dedicated recipe |
| [ ] | [6. Reusable artifact providers](#6-reusable-artifact-providers) | P2 | High | Can start independently | New file types reuse storage, review and provenance conventions |
| [ ] | [7. Extensible skills](#7-extensible-skills) | P2 | Medium | 1, 2, 4 for Plan access | Auditors can extract selected fields into reusable files |
| [ ] | [8. Smaller planning capabilities](#8-smaller-planning-capabilities) | P3 | High | 1, 5 for cross-workflow use | A second task can reuse a planning result independently |
| [ ] | [9. Workspace definitions](#9-workspace-definitions) | P3 | Medium | 2, 4 | A new workspace can select existing goals and profiles declaratively |

Multiple simultaneous readings per document are a separate, larger follow-up to item 2. They are unnecessary for the first milestone.

## 1. Shared document intelligence

**First increment.** Add a read-only provider alongside the [context adapters](../backend/app/agent/context/adapters.py). Reuse [document context](../backend/app/document_context.py), [search](../backend/app/document_search.py) and the existing [resolver](../backend/app/agent/context/resolver.py). Start with one named document, then support a bounded selection.

The following YAML illustrates a consumer contract. All YAML in this document is design notation. The initial implementation can use typed Python declarations.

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

The caller specifies the permitted document IDs, purpose, representation, budget and fallback. The provider returns the selected material, source and reading identities, profile version, citation IDs and pages, review state, coverage, omissions and reasons for fallback. Keep source quotations, model interpretations and human edits distinguishable.

| State | Proposed default for downstream use |
| --- | --- |
| Current active reading | Supply requested fields and supporting excerpts. Include review state. Allow a consumer to require reviewed material. |
| New candidate awaiting acceptance | Continue using the compatible active reading. If none exists, follow the fallback policy. Candidate availability may satisfy generation readiness without authorizing downstream use. |
| Human-edited summary or notes | Use the effective edited text. Never restore superseded structured claims from the original generated object. Retrieve source passages if structured fields are unavailable. |
| Missing, stale or incompatible reading | Use allowed excerpts or raw pages, or report missing input. Generating a replacement requires an explicit preparation step. |
| Partial coverage or budget truncation | State what was supplied and omitted. Block consumers requiring complete coverage. |
| No applicable exposure | Return an empty list. A neutral message must never count as an observation. |

**Acceptance checks**

- [ ] A read request makes no generation calls and changes no readings, reviews or assessments.
- [ ] The same source can supply a short summary to one consumer and cited details to another. Neither receives unrelated documents.
- [ ] Tests cover each state above, moved citations, visual evidence, missing pages and bounded inputs.
- [ ] Existing APM, RCM and Q&A paths remain unchanged until each consumer has a parity test.

## 2. Analysis profile registry

The profile decision currently spans [document analysis](../backend/app/document_analysis.py), [execution](../backend/app/agent/documents_execution.py), [workers](../backend/app/agent/workers/plan_documents.py), [persistence](../backend/app/agent/executors/documents.py), search and the [reader](../frontend/src/components/DocumentsTab.vue).

Register a profile with an ID, version, supported categories and modalities, stage workers, output schema, validators, Markdown rendering, search projection and reader labels. Keep workspace defaults separate from the profile definition. The workspace selects the perspective and the source category guides extraction within it. Preserve the independent `standard` and `structured` capture modes.

| Profile | Information to extract | Status |
| --- | --- | --- |
| `audit_engagement` | Requirements, governance, controls and audit observations | Existing |
| `annual_planning` | Developments, forecasts, indicators, uncertainties, possible exposures and planning questions | Existing |
| `regulatory_compliance` | Applicability, obligations and deadlines | Example |
| `contract_review` | Commitments, liabilities, renewals and notice periods | Example |
| `strategic_research` | Trends, opportunities and market developments | Example |
| `meeting_analysis` | Decisions, actions, owners and deadlines | Example |
| `custom` | Fields from a validated user-defined schema | Example |

**Acceptance checks**

- [ ] Move the two existing profiles behind the registry without changing Audit prompts, workflow IDs or equivalent cache identities.
- [ ] Register a test profile without changing the execution adapter. Exercise text, image, single-section, grouped and final reduction paths where supported.
- [ ] Reject mismatched workspace/profile combinations. A version change invalidates affected readings and section notes without disturbing other profiles.
- [ ] Legacy engagement readings remain usable in Audit. Legacy audit-oriented readings in Plan remain visible for comparison and require a compatible replacement.

**Later increment.** Support concurrent readings of a regulation for compliance and strategic risk. Scope active and candidate pointers, section notes, overrides, sign-offs, search, provenance and invalidation by document and profile. Migrate legacy records to their original perspective, preserve reviewer decisions and test rollback before enabling a profile picker.

## 3. Annual Plan risk integration

Use item 1 in [risk scope](../backend/app/agent/context/risk_scope.py). Retain the [risk worker](../backend/app/agent/workers/risk_revision.py), [approval and execution flow](../backend/app/agent/risk_execution.py) and deterministic assessment calculations.

```mermaid
flowchart LR
    A[Selected documents] --> B[Get current readings and source excerpts]
    B --> C[Identify possible drivers]
    C --> D[Map to in-scope units]
    D --> E[Project proposed changes]
    E --> F[Review under existing approval policy]
    F --> G[Commit authorized changes]
```

1. Supply only explicitly attached documents. Keep existing raw-page behavior available when a suitable reading is unavailable.
2. Separate source evidence from generated analysis in the context manifest. The current validator collects strings from document content. Adding generated text to that collection could let a model-generated number validate itself.
3. Validate indicator figures against the cited source passages or explicit user instruction. Require attached source IDs for new drivers. Keep links to the particular excerpts that support each proposal.
4. Treat potential exposure as a hypothesis. Check relevance against the actual universe, methodology and instructions. Preserve omitted-unit reporting, preview calculations, approval mode, conflict checks and atomic commits.
5. Include the consumed reading version, effective edits and source hashes in dependencies. Recheck before committing a proposal if inputs have changed.

### FM Plan acceptance scenario

Use a fixture or disposable copy of **FM Plan → PR-10-August-2026-1**, the SBP release dated 10 August 2026. The reference refresh produced 12 cited passages and three implications. Use those counts to identify the saved example. Future generations may phrase or group points differently.

| Source signal | Planning question to preserve |
| --- | --- |
| Energy, freight and insurance costs and supply disruptions | Which activities depend on imported inputs or shipping routes, and how material is the exposure? |
| El Niño and flooding | Which facilities, suppliers or routes could be interrupted? |
| Delays to structural reforms | Which plans depend on export growth or productivity assumptions? |

- [ ] With only a pending replacement and a stale active reading, verify fallback and no silent acceptance. Accept the candidate in the fixture and repeat.
- [ ] A revision can use all three implications with source links and zero repeated document-analysis calls. Risk revision itself may still require a model call.
- [ ] Reject an indicator figure present only in generated prose. Preserve the source's dates, ranges, units and forecast qualifications.
- [ ] Without a methodology or eligible units, report missing inputs. Use a separate seeded fixture for the complete revision test.
- [ ] Reading a document alone changes no drivers, scores or assessments. Rejecting a proposal in permission mode leaves the assessment unchanged.

## 4. Public goal registry

The code already centralizes some policy in [capabilities](../backend/app/agent/capabilities/__init__.py). Consolidate the remaining choices across [routing](../backend/app/agent/routing.py), [commands](../backend/app/agent/commands.py), [file operations](../backend/app/agent/file_graph.py), [agent tools](../backend/app/agent/loop_tools.py), [API routes](../backend/app/routes/document_routes.py) and UI availability.

```yaml
id: analyze_documents
label: Analyse documents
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

Resolve the named outcome sets from the [document workflow](../backend/app/agent/workflows/documents.py). Audit includes `documents.schemas_stamped`. Plan requests only `documents.analysis_generated` and its prerequisites. Keep review and sign-off as distinct user actions. Use server-side validation for workspace, targets, action, resolved dependencies and write scope. Expose allowed actions, labels and reasons for unavailability to the frontend.

**Acceptance checks**

- [ ] API, slash command, file action, preview, agent and UI produce the same goal and scope for the same request.
- [ ] Plan cannot request APM, RCM, evidence-schema generation or register writes through document analysis. Reject mixed unauthorized requests before scheduling work.
- [ ] Internal prerequisites stay private unless separately exposed. Existing Audit actions and approval behavior remain available.

## 5. Composable workflows

[Workflow selection](../backend/app/agent/capabilities/__init__.py) currently chooses the narrowest registered graph covering every requested outcome. A combination that spans graphs can fail even when both operations exist. Registration, scope, budgeting and [dispatch](../backend/app/agent/workflow_dispatch.py) also require separate wiring.

**5a. Consolidate registration.** Give each workflow one definition with its ID, graph, registry, templates, scope builder, budget estimator, runner factory and projections. Move shared document hooks alongside the execution bindings. Migrate Documents first. Compare resolved plans, budgets, worker choices and receipts with the existing path. Preserve persisted IDs and equivalent hashes.

**5b. Prove composition with a single recipe.** In Audit, run a named `over_notes` skill on selected policies. When notes are missing, the [current skill implementation](../backend/app/agent/capabilities/skills.py) asks the user to analyse the document first. Let this recipe explicitly prepare missing compatible notes. Keep ordinary skill runs free of implicit preparation.

```yaml
id: extract_renewal_deadlines
workspace: audit
inputs: [document_ids, skill_version]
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

**5c. Try a second recipe.** Reuse the existing requirements graph for compliance. Validate the full chain before generalizing composition across domains.

```mermaid
flowchart LR
    A[Regulation section notes] --> B[Register obligations]
    B --> C[Map against selected policies]
    C --> D[Identify coverage gaps]
    D --> E[Draft a cited report]
    B --> F[Scope a checklist]
```

The existing outcomes are `documents.requirements_registered`, `documents.requirements_mapped` and `documents.checklist_scoped`. The report is a proposed downstream step. A checklist can stop before policy comparison.

**Acceptance checks**

- [ ] Validate input and output types, supported workspaces, allowed writes, cycles, missing producers and scope before execution.
- [ ] A recipe distinguishes reading an existing input, preparing missing work and explicitly refreshing it. A request to revise a matrix cannot silently regenerate it.
- [ ] Pin the resolved graph, implementation versions, skill version and selected IDs. Resume from durable proposals and receipts without repeating a completed call or write.
- [ ] Repeat an unchanged request without new model calls. Replace one policy and rerun only affected units and dependent outputs.
- [ ] Report partial coverage, withheld inputs and failures. Preserve each step's approval rules, including explicit human decisions.

## 5d. Agent-driven capability orchestration

**User experience.** A person asks for a result without naming a workflow, knowing a capability ID or specifying the sequence of steps. The agent can answer directly from available material, select a tested recipe, or propose a new combination of permitted operations. Prefer the smallest plan that satisfies the request.

### Current behavior and target

The [agent loop](../backend/app/agent/agent_loop.py) can already choose tools and request outcomes. Its [instructions](../backend/app/agent/prompts.py) tell it to inspect relevant artifacts and preview the first run using `run_outcomes` with `plan_only`. The [tool layer](../backend/app/agent/loop_tools.py) checks workspace availability. The backend resolves prerequisites and reports reuse and blockers. The agent can request successive runs, but a single outcome set must fit a registered graph. Some selection guidance is still written by hand in prompts.

| Level | Behavior | Status at baseline |
| --- | --- | --- |
| 1 | Execute a predefined workflow from a command or button | Supported |
| 2 | Select available tools, workflows and outcomes from a prompt | Supported within registered workflows |
| 3 | Compose a validated plan from reusable capabilities across workflows | **Primary target** |
| 4 | Draft a bounded skill when the catalog lacks a suitable operation | Partially supported through [skill authoring](../backend/app/skills.py). General integration with planning is proposed. |
| 5 | Save a successful composition as a versioned, reusable recipe | Proposed. Require explicit review before publication or reuse by others. |

### How a prompt becomes a plan

```mermaid
flowchart TD
    A[Understand intent and requested deliverable] --> B[Inspect workspace, scope and existing artifacts]
    B --> C[Discover allowed goals, capabilities and skills]
    C --> D[Select a recipe or propose steps and input bindings]
    D --> E[Backend validates and previews the plan]
    E -->|Missing input or ambiguous scope| F[Explain the blocker or ask a focused question]
    E -->|Valid| G[Execute with existing approvals and limits]
    G --> H[Check receipts, evidence, coverage and requested deliverable]
    H -->|Gap within scope and budget| C
    H -->|Objective met| I[Deliver results and cite sources]
    H -->|Blocked or budget exhausted| J[Report partial results and remaining gaps]
```

1. **Interpret intent.** Identify the requested deliverable, targets, time period and permitted changes. Distinguish answering, recommending, drafting, revising and applying changes. Ask only when ambiguity materially changes scope or consequences.
2. **Inspect state.** Resolve named document, unit, year, matrix or file references. Check available readings, currentness, review status, coverage and locks. Keep a named request scoped to its targets.
3. **Discover and select.** Filter the catalog by workspace, permissions, supported inputs and desired output. Prefer current compatible artifacts and tested recipes. Use descriptions and examples to choose among eligible candidates. Keep private prerequisites out of the agent's callable set.
4. **Propose and preview.** Submit registered IDs, exact targets, input references, output bindings and intended effects. The backend resolves dependencies, checks types, rejects cycles and unauthorized writes, estimates cost and shows what will run, be reused or remain blocked. Preview performs no writes.
5. **Execute and adapt.** Run through the existing scheduler. Evaluate actual receipts and coverage after each step. Replan only for an identified gap within the original authority and remaining budget. Stop on repeated plans without progress. Preserve completed work on retry.
6. **Verify completion.** Compare the result with the requested deliverable. Show citations, created or changed files, omitted material and unresolved decisions. A successful tool call alone cannot establish that the user's objective was met.

### Machine-readable capability descriptions

Extend the existing [capability contract](../backend/app/agent/workflow.py) with discovery metadata. Generate the agent's catalog from the same registrations used by the goal registry and backend validation. Keep input types, actual dependencies, write permissions and approval policies authoritative in code. Descriptions help the model choose and cannot grant access.

The following example describes a **proposed** reusable operation. Today, Audit can build a requirement register from section notes through `documents.requirements_registered`. Annual Plan currently lacks that write capability. A future Plan use would require an explicit workspace policy change.

```yaml
id: documents.extract_obligations
description: Extract cited obligations from regulatory and policy documents
use_when:
  - Identify compliance requirements
  - Prepare a regulatory checklist
avoid_when:
  - The user only wants a summary
  - The user wants to assess actual compliance
inputs:
  - type: document_section_notes
    required_fields: [requirements]
outputs:
  - type: obligation_register
requires: [documents.analysis_chunks_ready]
workspace_types: [audit]
execution:
  type: model
  reusable: true
  supports_partial: true
effects:
  writes: [requirement_register]
  approval: workspace_policy
```

The planner should recognize when a profile lacks required fields. For example, an annual planning summary cannot substitute for section-level obligations. If no permitted producer can supply the material, report the gap and offer a supported alternative.

### Decision ownership

| Decision | Owner |
| --- | --- |
| Interpret intent, select suitable operations and propose their order | Agent |
| Resolve required dependencies, validate input bindings and determine reuse | Backend resolver |
| Enforce workspace scope, budgets, permissions, approval gates and locks | Backend runtime |
| Calculate dates, figures, overlaps and projected scores | Deterministic local code and Polars |
| Validate citations and outputs, persist changes and record provenance | Validators and executors |
| Evaluate whether the deliverable answers the prompt | Agent using receipts, coverage and evidence |
| Make professional judgments, sign off and resolve reserved decisions | Auditor |

### Prompt-based acceptance scenarios

These examples describe target behavior. They can become integration fixtures as the underlying capabilities become available.

**Annual Plan — recommendations only**

> Review the latest SBP monetary policy report and identify which business units may require increased audit attention.

Resolve the latest applicable release held in the workspace and state its date. Reuse its compatible active reading or retrieve cited source passages. Identify possible drivers, inspect the audit universe and existing assessments, map exposures to supported units and explain which deserve attention. If only the FM Plan release is available, identify it as the release and disclose the limits of that source. If the universe is missing, give conditional questions without inventing units. Do not invoke a score-changing revision for a recommendation request.

**Audit — procurement program**

> Review procurement policies, identify control weaknesses and prepare an audit program.

Scope the selected policies, reuse or prepare readings, extract requirements, identify processes and risks, map documented controls, flag possible design gaps and draft procedures. Reuse a relevant approved matrix where available. Missing policy language alone does not prove a control failed in operation. Preserve manual rows and existing tests. Leave procedure execution and sign-off to separately authorized work.

**New task — contract expiry register**

> Review all vendor contracts and prepare a register of contracts expiring within 90 days.

Discover in-scope contracts, extract cited expiry dates and renewal terms using an available profile or accepted skill, validate dates, filter locally with Polars and create a reviewable register. Record the as-of date and window boundaries. Report missing dates, ambiguous renewals, duplicates and unreadable material separately. If a required extractor is unavailable, surface that gap or propose a bounded skill. This scenario tests whether a new task can be completed without a dedicated contract-expiry workflow.

### Incremental delivery and acceptance checks

- [ ] **Discovery first.** Expose allowed operations, input requirements, effects and examples. Test equivalent prompts and misleading near matches. A newly registered eligible operation can be discovered without adding a task-specific routing branch.
- [ ] **Preview next.** For each example above, assert the selected targets, intended result, required inputs, permitted writes and forbidden actions. Allow equivalent valid sequences. A request for advice produces no assessment writes.
- [ ] **Execute one composition.** Use the item 5b skill recipe as a reference. Show that the agent can assemble equivalent steps from the catalog, reuse current notes and stop when a required field is missing.
- [ ] **Exercise recovery.** Reject unknown IDs, cross-workspace references and attempts to bypass approvals. Simulate a stale input, partial extraction, a failed step, a repeated plan and restart after approval. Verify bounded retries and no duplicate writes or billing for completed work.
- [ ] **Evaluate outcomes.** Capture the selected IDs, source refs, preview, actual calls, omissions, receipts and completion status. Compare task success, unsupported claims, unnecessary calls and cost against the tested recipe.
- [ ] **Preserve explicit workflows.** Direct commands and established APM, RCM and risk workflows remain independently runnable. Saving a composition or accepting a new skill requires its own user decision.

## 6. Reusable artifact providers

Build on [artifact kinds](../backend/app/artifact_kinds.py), [file types](../backend/app/file_types.py), [engagement files](../backend/app/engagement_files.py), [provenance](../backend/app/artifact_provenance.py) and [sign-off](../backend/app/sign_off.py). Start by adapting an existing read-only projection, then migrate one write path with compatibility tests.

| Structure | Example deliverables | Existing starting point |
| --- | --- | --- |
| Markdown document | Research note, executive summary, memorandum | Working files and Markdown rendering |
| Structured register | Obligations, checklist, action tracker | Requirement registers |
| Matrix | RCM, responsibility matrix, gap assessment | Matrix and register files |
| Assessment | Risk rating, maturity assessment | Annual Plan methodology and assessment records |
| Evidence collection | Supporting documents and test records | Document inventory and evidence references |
| Report | Audit, compliance or board report | Report drafting and export |

Each provider declares identity, storage, validation, material hash, parents, indexing, review, viewer, editing, generation and export support. Preserve domain-specific invariants where needed. An RCM retains matrix membership, cycle relationships and test references. A sign-off remains bound to the content a person reviewed.

Keep three relationships separate. A **target** is what the user acts on. An **input** is the material a capability consumes. An **output** is what it writes. For example, a reading targets a document, consumes its source and writes a document analysis. Use targets for action discovery, inputs for freshness, and outputs for file writers. Record actual input references and hashes, and preserve exceptions such as the [live APM reference](../backend/app/artifact_kinds.py#L425).

**Acceptance checks**

- [ ] Existing refs, file locations, hashes, links, export formats and review decisions survive migration.
- [ ] Reconcile one documented `PRODUCES_MISMATCHES` entry at a time. Preserve explicit ordering and approval exceptions in `GRAPH_MISFITS` until equivalents exist.
- [ ] A new register-style deliverable can reuse an existing provider. Add a dedicated kind only for an independent lifecycle or validation requirement.

## 7. Extensible skills

Extend the existing [skill definitions](../backend/app/skills.py), [skill workflow](../backend/app/agent/workflows/skills.py) and [free files](../backend/app/free_files.py). The initial Audit recipe in item 5 can use existing note fields. This item adds access to profile-specific material.

1. Let a profile expose a typed set of fields that skills may request. Retain the existing field names for older skills.
2. Validate field names, accepted skill version, supported input kinds and output schema before the run. Distinguish an empty field from unavailable input.
3. Add one bounded Plan task, such as extracting published economic indicators and their forecast horizons into a cited file. Enable it explicitly through the goal registry.
4. Retain local sandbox execution for script mode, bounded model context, output provenance, coverage and human acceptance of drafted skills.

**Acceptance checks**

- [ ] An auditor can add a bounded extraction using a skill definition, instructions and output schema without editing an executor.
- [ ] A skill cannot request fields absent from its profile, widen row permissions, or write risk assessments through a file-output task.
- [ ] A partial run reports supplied and withheld material. Changes to consumed notes or the skill version invalidate dependent results.

## 8. Smaller planning capabilities

Keep the [planning capabilities](../backend/app/agent/capabilities/planning.py) and [Audit dependencies](../backend/app/agent/workflows/audit.py) operational while extracting useful results one at a time. Begin with a cited risk-identification result only after identifying two consumers and defining how each validates it.

| Area | Candidate reusable operations |
| --- | --- |
| APM | Understand the business, identify processes, propose scope, identify risks, formulate objectives, draft the memorandum |
| RCM | Identify risks and controls, map controls to risks, assess design, identify coverage gaps |
| Annual Plan | Extract potential drivers, map affected units, assess changes, prioritize coverage |
| Findings | Consolidate exceptions, identify criteria, assess impact, draft the narrative |
| Reporting | Select approved content, summarize results, draft sections, render the deliverable |

A shared risk-identification result could contain the source claim, cited evidence, possible exposure, affected activity and uncertainty. The APM consumer determines scope relevance. The RCM consumer maps to the selected matrix and cycle. The annual planning consumer checks the universe and methodology. Scores, approved controls and conclusions remain under their owning domain.

**Acceptance checks**

- [ ] Two consumers reuse a validated result with their own context limits. Compare model turns, latency and output coverage with the previous flow.
- [ ] Drafting or revising one matrix preserves other matrices, manual rows, existing test links and review state where content is unchanged.
- [ ] Preserve the live APM reference, template-driven narratives, approval gates, finding provenance and report content rules.
- [ ] Defer splits that add calls without independent reuse, clearer validation or measurable savings.

## 9. Workspace definitions

Move defaults and available actions into a workspace declaration. The goal registry owns what each goal supports. The workspace selects a subset and supplies defaults. Resolve the intersection on the server and retain permission checks at the execution boundary.

```yaml
kind: audit_plan
default_reading_profile: annual_planning
goals: [analyze_documents, risk_revision]
document_categories: [regulation, policy, minutes, background]
```

This example covers document reading and risk revision only. Preserve unrelated workspace actions during migration. The category list describes eligible narrative analysis inputs.

**Acceptance checks**

- [ ] A test workspace can expose an existing reading goal with a different approved profile without adding workspace branches to the runner or reader.
- [ ] Unknown kinds, unsupported goals and unauthorized dependency chains fail closed. Workspace declarations cannot grant access to another workspace's data.
- [ ] Audit and Annual Plan retain their existing navigation, stored identity, permissions, scope limits and review behavior.

## How to choose an extension

Start with an existing action, skill or ordinary file. Add a capability when the work needs domain validation, independent reuse or controlled writes. Use a new artifact kind when the result needs a lifecycle existing providers cannot represent.

| Need | Start with |
| --- | --- |
| Fulfill an unfamiliar prompt using available operations | Agent selection and validated composition under item 5d |
| View the same document from another perspective | Reading profile |
| Ask a bounded question or extract deadlines into a file | Skill |
| Save a research note into Documents | [Save to Documents](../backend/app/agent/actions_documents.py), a targeted action available in both workspace kinds |
| Extract obligations and build a checklist | Existing document analysis and requirement-register capabilities in Audit |
| Prepare inputs, run an extraction and produce a reviewed deliverable | Recipe over existing capabilities |
| Reuse a result that needs its own validation, retry or cache | Capability |
| Track ownership, deadlines, status and closure | Register, then a dedicated artifact provider if its lifecycle requires one |
| Package approved goals for another business context | Workspace definition |

## Delivery and regression checklist

Apply these checks to each increment. Keep changes small enough to revert independently.

- [ ] Record the current behavior and a failing example before changing a boundary. Compare Audit and Plan on the same narrative source.
- [ ] Run tabular computations locally in Polars. Preserve the existing context permissions, caps and withheld counts. Reuse the resolver for every new model input.
- [ ] Keep model workers separate from persistence. Guard commits with workspace revisions and parent hashes. Preserve provenance, review decisions, retry limits and replay.
- [ ] Test empty input, partial input, stale material, a pending candidate, human edits, unauthorized requests and interruption during approval where applicable.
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

**Completion criterion.** A user can describe a new task in ordinary language and receive a verified result from a permitted combination of existing capabilities, or a precise explanation of what is missing. A developer can add a recipe over existing capabilities and artifact types in one domain module with tests. The scheduler, global routing, persistence core and existing workers need no edits. An auditor can add a bounded extraction with a skill alone.
