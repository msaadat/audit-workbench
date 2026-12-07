# Audit Workbench — Flexible Shell & UI Redesign

> Design proposal for reorganizing the engagement shell, navigation, and work surfaces around the file-first, multi-audit-type architecture.
> For the current backend model this shell reflects, see [architecture.md](architecture.md).
> For related open framework items (`Make current` UI, starter file sets, criteria generalization), see [roadmap.md](roadmap.md).

---

## 1. Problem Statement

The backend has moved to a flexible, file-centric engagement model (`artifact_kinds.py`, `engagement_files.py`, `file_types.py`, `criteria.py`, and demand-driven execution via `/engagement/current`). Engagements are no longer limited to a single Risk & Control Matrix (RCM) controls audit—the platform now supports Requirement Registers (checklists and compliance gap assessments), multiple RCMs, freeform Markdown working files and user folders, auditor- and agent-authored skills, and standalone analytics reviews.

The frontend shell has not caught up with that architecture:

1. **Four visual skins over one rigid RCM spine.** `EngagementRecordTab.vue` offers four layouts (`List`, `Board`, `Phases`, `Overview`), but all four render the exact same 12-stage `_SPINE` from `backend/app/engagement_record.py` (`Sources → APM → Cycle design → RCM → Test programme → Fieldwork → Control conclusions → Working papers → Findings → Report`). On a checklist audit, compliance gap assessment, or EDA review, most of those stages do not apply, yet they dominate the landing screen while `Requirement registers` remains hidden until one already exists.
2. **Fragmented, flat navigation.** Removing the old surface rails turned the Engagement Record into the index, which forced navigation to split across three inconsistent places:
   - Record stage rows and inline door links,
   - Three cross-cutting links bolted onto the Record header (`Chain`, `Files`, `Review`),
   - A 16-item dropdown (`SectionSwitcher.vue`) tucked behind a small chevron next to the engagement name in `AppHeader.vue`.
3. **Disparate and buried UIs.** Capabilities added over time landed wherever an anchor happened to exist:
   - **Gap assessment** is launched from a lone button inside `DocumentsTab.vue`.
   - **Criteria sources** (which files Findings and the Report draw from) is hidden inside `RegistersTab.vue` (`CriteriaSources.vue`), invisible unless the user opens Registers.
   - **Methodology / Knowledge packs** are buried inside the overflow menu of `DocumentsTab.vue`.
   - **Skills** are only reachable by opening `Files` and expanding the `Skills` folder (`FilesView.vue` → `SkillPanel.vue`).
   - **Templates** (`apm`, `finding`, `report`) are split into three separate dialogs across `ApmView.vue`, `FindingsTab.vue`, and `ReportView.vue`.
   - **Cycle design & rulesets** sit as a top-level destination (`CycleTab.vue`) even though `artifact_kinds.py` already models cycle and rulesets as *members of each RCM file*.
   - **`Files` is a detour page.** Clicking a structured artifact in `FilesView.vue` shows a metadata/sign-off card with an "Open in X" link instead of opening the artifact directly.

---

## 2. Design Principles

1. **Reflect what *this* engagement actually holds.** Navigation and the landing page are derived from the workspace's files (`GET /files/tree`), declared criteria (`criteria-sources`), and file graph (`file_types.py`)—never from a single hardcoded controls-audit checklist.
2. **One mental model: the Engagement Binder.** Every input, structured work product, register, freeform working file, and skill output lives in one coherent binder tree. Clicking any item opens its viewer directly in the main canvas.
3. **Separate work from pulse, and work from setup.** Cross-cutting status (`Overview`, `Review`), engagement content (`Sources`, `Work Products`, `Files`), and configuration (`Skills`, `Engagement Setup`) occupy distinct, predictable zones instead of sharing one flat list.
4. **Starter shapes, never cages.** Creation presets configure a clean starting shape (Controls Audit, Checklist, Gap Assessment, Data Review, Blank), but any engagement can add any artifact type later via a single **`+ New`** entry point.
5. **Preserve the calm, human-gated aesthetic.** Keep the single 44 px `AppHeader`, the right-side collapsible `AssistantPanel`, local-first speed, and explicit per-act human sign-off.

---

## 3. Target Shell Layout

The shell introduces a **collapsible left Engagement Binder rail** (~230–250 px, collapsible to a slim toggle when reading wide grids or reports) paired with the existing `AppHeader` and right-side `AssistantPanel`.

```text
+-----------------------------------------------------------------------------------+
| [✓] Engagement Name / Current Item                    [+ New v] [Assistant]  [⋮]  |
+--------------------------+-----------------------------------------+--------------+
|  PULSE                   |                                         |              |
|  • Overview              |                                         |  Assistant   |
|  • Review           (4)  |                                         |  Sidecar     |
|                          |          Active Work Surface            |  (collapsible|
|  SOURCES                 |                                         |   drawer)    |
|  • Documents        (84) |   • Structured files open their rich    |              |
|  • Data             (25) |     viewer directly (RCM, Register,     |              |
|  • Analysis         (24) |     Documents, Data, Findings, Report)  |              |
|                          |   • Freeform files & skill outputs      |              |
|  WORK PRODUCTS (dynamic) |     open inline in the file viewer      |              |
|  • Planning (APM)        |   • Contextual lenses (Trace / Chain)   |              |
|  • Criteria              |     open from rows, findings, citations |              |
|    ├ Main RCM       (32) |                                         |              |
|    └ ISO Gap Reg.   (48) |                                         |              |
|  • Testing          (54) |                                         |              |
|  • Findings         (15) |                                         |              |
|  • Draft Report          |                                         |              |
|                          |                                         |              |
|  FILES                   |                                         |              |
|  v Working files/        |                                         |              |
|    ├ Walkthrough.md      |                                         |              |
|    └ Branch notes.md     |                                         |              |
|  > Skill outputs/        |                                         |              |
|  + New folder / file     |                                         |              |
|--------------------------+                                         |              |
|  TOOLKIT & SETUP         |                                         |              |
|  • Skills            (6) |                                         |              |
|  • Engagement setup      |                                         |              |
+--------------------------+-----------------------------------------+--------------+
```

### Top Bar (`AppHeader.vue`)
- **Left:** Brand mark → All engagements → Engagement name (opens `Overview`) → Current item crumb (e.g., `Criteria > ISO Gap Assessment`, or `Working files > Walkthrough.md`).
- **Retires `SectionSwitcher.vue`:** The binder rail makes the hidden 16-item dropdown redundant. On narrow screens or when the rail is collapsed, a single rail-toggle button on the left reopens the binder as an overlay.
- **Right:**
  - **`+ New ▾`** quick-create menu (consistent entry point across every audit type): Import files/folders, New Checklist, New Gap Assessment, New RCM, New Data/Document Test, New Markdown file, Run Skill.
  - **`Assistant`** toggle (unchanged teleported state button: idle / working / needs you).
  - **`⋮` kebab** (Theme, Presentation size, Vision profile, Diagnostics, About, Account).

---

## 4. Information Architecture — The Five Layers

### 4.1 Pulse (Always Present)
Cross-cutting views that answer *"where does this engagement stand, and what needs a human?"*
- **Overview:** Single adaptive engagement home (see Section 5).
- **Review (with live badge count):** The unified human sign-off inbox (`ReviewQueue.vue`) covering all six sign-off acts (findings confirmed, RCM rows reviewed, cycle rules approved, document readings reviewed, freeform files signed off, skills accepted). Pinning it at the top of the rail with a count makes human-gating first-class rather than a hidden link.

### 4.2 Sources (Inputs & Exploration)
Everything brought into the workspace and explored before or alongside formal audit criteria:
- **Documents:** Document inventory, extraction, classification, readings, evidence type schemas/vocabulary, and document Q&A.
- **Data:** Unified tabular workbench combining `Source tables` (`DataTab.vue` — profiling, preview, joins, table validation) and interactive `Query` (`QueryTab.vue`). Both already stay mounted together in `WorkbenchView.vue`; unifying them eliminates a stray top-level destination.
- **Analysis:** Saved analyses, profiling procedures, and EDA memos (`AnalysisTab.vue`).

### 4.3 Work Products (Dynamic per Engagement)
Driven by what actually exists in `engagement_files` and `criteria-sources`, rather than a fixed controls-audit pipeline:
- **Planning (APM):** Shown when an APM exists or the engagement shape includes planning.
- **Criteria:** Lists every active criteria file *by name*, uniting RCMs and Requirement Registers under one clear concept:
  - Each **RCM** (e.g., `Main RCM`, plus any additional matrices from `rcm_files.py`). Inside an RCM view, sub-tabs hold `Matrix` | `Cycle & Rulesets` | `Working Papers`.
  - Each **Requirement Register** (e.g., `Branch Visit Checklist`, `ISO 27001 Gap Assessment`) directly addressable in the rail—no need to open an opaque "Requirement registers" container first.
- **Testing:** Unified testing hub (`Data tests` | `Document tests` tabs with a shared status/coverage header). Hidden on engagements with no tests and no test-bearing starter shape (e.g., pure manual checklist or pure EDA review), and added on demand via `+ New`.
- **Findings:** Findings register and consolidation triage (`FindingsTab.vue`), already criteria-agnostic.
- **Report(s):** Draft audit report (`ReportView.vue`), naturally extensible to multiple report files per engagement (`roadmap.md` §1.3).

### 4.4 Files (Freeform User Folders & Skill Outputs)
Replaces the standalone `FilesView.vue` tree detour by placing the user's freeform folder tree directly inside the binder rail:
- Shows user folders under `Files/` (`Working files/`, `Skill outputs/`, custom folders) with create/rename/delete folder, drag-to-move, upload Markdown/text/JSON, and inline `+ New file`.
- Selecting a freeform Markdown file, uploaded file, or skill output opens a clean **File Viewer/Editor** directly in the main canvas—with its provenance, coverage notice (`complete` / pages withheld), folder selector, and sign-off bar.
- Built-in projected files (APM, RCM, Registers, Documents, Findings, Report) are no longer duplicated in a second tree just to bounce users back to their real pages.

### 4.5 Toolkit & Setup (Pinned at Bottom of Rail)
Gives all engagement-level tools and configuration one predictable home:
- **Skills:** First-class view for browsing, running, authoring, editing, and accepting workspace and reusable skills (lifted out of the hidden `Files/Skills` folder).
- **Engagement Setup:** Consolidates three currently scattered settings into one tabbed page:
  1. **Scope & Criteria:** Engagement brief (entity, period), agent execution mode, and the `CriteriaSources` selector (which RCMs/registers feed Findings and the Report).
  2. **Templates:** Unified editor for workspace Markdown templates (`apm`, `finding`, `report`, plus future templates like `interview`). Individual pages (`ApmView`, `FindingsTab`, `ReportView`) keep a lightweight *"Edit template"* shortcut linking straight to the matching tab.
  3. **Knowledge Packs:** Upload, inspect, and search firm methodology / knowledge packs (moved out of `DocumentsTab.vue`'s overflow menu).

---

## 5. Adaptive Overview (Replacing the 4 Record Layouts)

`List`, `Board`, `Phases`, and `Overview` in `EngagementRecordTab.vue` collapse into **one Adaptive Overview** that works identically well for controls audits, checklists, gap assessments, EDA reviews, and freeform workspaces.

### Structure of Overview

1. **Now Band (Live Run or Actionable Next Step)**
   - **While a run is active:** Single live progress bar (current unit/stage, elapsed time, waiting-for-approval/input banner, "Watch in Assistant" action).
   - **While idle:** Two balanced panes:
     - **Needs a person:** Top items from the sign-off queue / open review gates, with a link to `Review` when more exist.
     - **Next / Make current:** Recommended next action or stale-file refresh powered by `file_graph.py` (`/engagement/current` preview + run)—surfacing the backend's demand-driven `"Make current"` capability (`roadmap.md` §1.1) directly in the UI.
2. **Active Workstreams (Adaptive Progress)**
   - Renders *only* the workstreams present in this engagement's active graph/criteria:
     - *Controls audit:* Shows the familiar 4-phase progression (Sources → Planning & RCM → Testing → Findings & Report) with counts, readiness, and direct links.
     - *Checklist audit:* Shows Sources → Checklists (answered / total / exceptions) → Findings → Report. No APM, Cycle, RCM, or Working Papers rows.
     - *Compliance gap assessment:* Shows Regulation & Policies → Coverage Register (covered / partial / gap) → Findings → Report.
     - *Data analytics review:* Shows Source Tables → Analyses & EDA Memo → Working Files.
     - *Blank / Freeform:* Shows Sources + Working Files + quick-start cards (*"Start a checklist"*, *"Run a gap assessment"*, *"Draft an RCM"*, *"Run a skill"*).
3. **Run History & Cost Footnote**
   - Preserves the honest run/attempt/elapsed-time summary from the current record footer.

---

## 6. Engagement Creation — Starter Shapes

Update `NewEngagementDialog.vue` to let the auditor pick a starting shape (aligned with `roadmap.md` §1.3) rather than always previewing the 20-step RCM pipeline:

| Starter Shape | Initial Criteria / Active Work Products | What Is Hidden Initially |
|---|---|---|
| **Controls Audit (RCM)** | APM, Main RCM (with Cycle & Rulesets), Testing, Findings, Report | Requirement Registers |
| **Checklist / Inspection** | Requirement Register (import workbook, extract from doc, or build by hand), Findings, Report | APM, Cycle, RCM, Testing (until added) |
| **Compliance Gap Assessment** | Documents (Regulation + Policies), Coverage Register, Findings, Report | APM, Cycle, RCM, Testing (until added) |
| **Data Analytics Review** | Data (Tables & Query), Analysis (Procedures & EDA Memo), Working Files | APM, Criteria, Testing, Findings, Report |
| **Blank / Freeform** | Sources (Documents, Data), Files, Skills, Assistant | All structured audit phases until added via `+ New` |

**Non-locking rule:** Choosing a shape only sets initial `criteria_sources` and starter visibility metadata on the workspace manifest. Any engagement can add an RCM, a Checklist, a Gap Assessment, a Test, or a Report later via `+ New`, and the binder rail and Overview immediately include it.

---

## 7. Complete Surface Consolidation Map

| Current Surface / Hidden Control | Proposed Home | Notes |
|---|---|---|
| `EngagementRecordTab.vue` (`List` / `Board` / `Phases` / `Overview`) | **Overview** (single adaptive view) | Eliminates 3 redundant layout components (`RecordBoardView`, `RecordPhasesView`, `RecordOverviewView`). |
| `SectionSwitcher.vue` (16-item header dropdown) | **Binder Rail** (collapsible left sidebar) | Removes hidden navigation; rail toggle handles narrow viewports. |
| `FilesView.vue` (standalone page with "Open in X" detour) | **Binder Rail `Files` section** + direct `/files/:id` viewer | Structured files open their own pages directly; freeform files & skill outputs open inline. |
| `CycleTab.vue` (top-level page) | Sub-tab inside **RCM** (`Rows` \| `Cycle & Rulesets` \| `Working Papers`) | Aligns with `artifact_kinds.py` (`cycle_ruleset` is a member of `rcm`). |
| `RegistersTab.vue` + `"Gap assessment"` button in `DocumentsTab.vue` | Individual registers under **Criteria** + `+ New → Checklist / Gap assessment` | Keep a contextual *"Assess regulation"* / *"Create checklist"* action on `regulation` documents in `DocumentsTab.vue`, routing directly to the created register. |
| `DataTab.vue` + `QueryTab.vue` | Unified **Data** workspace (`Tables & Profile` \| `Query` \| `Validation`) | Keeps both mounted in one host; removes a standalone top-level route. |
| `DataTestsTab.vue` + `DocTestsTab.vue` | Unified **Testing** workspace (`Data tests` \| `Document tests`) | Shared status/coverage header; ready for non-RCM criteria testing (`roadmap.md` §1.2). |
| `ChainView.vue` (stray link on Record bar & Switcher) | Contextual **Traceability lens** (drawer or sub-view) | Opened from an RCM row, a Finding, or a Report citation (`roadmap.md` §3 Evidence trace view). |
| `SkillPanel.vue` (buried under `Files/Skills`) | **Skills** under Toolkit + `+ New → Run skill` | First-class access across all engagement types. |
| `CriteriaSources.vue` (buried in Registers) | **Engagement Setup → Scope & Criteria** | Also surfaced as a quick link from Overview and Report when criteria are undeclared. |
| `Methodology knowledge` (buried in Documents overflow) | **Engagement Setup → Knowledge Packs** | Engagement-wide visibility rather than hidden inside Documents. |
| 3 Template dialogs (`ApmView`, `FindingsTab`, `ReportView`) | **Engagement Setup → Templates** | Retain lightweight *"Edit template"* deep links on each authoring page. |

---

## 8. Routing & Navigation Contract Impact

`useWorkspaceNavigation.ts` already decouples destination keys from URL paths, which keeps backend navigation targets (`target: { tab, query }`) backward-compatible during migration:

- **Preserved destination keys** (redirected cleanly where merged):
  - `record` → `/workspace/:id` (`Overview`)
  - `cycle` → `/workspace/:id/rcm/:matrixId?tab=cycle`
  - `query` → `/workspace/:id/data?tab=query`
  - `data-tests` → `/workspace/:id/testing?tab=data`
  - `doc-tests` → `/workspace/:id/testing?tab=documents`
  - `registers` → `/workspace/:id/registers/:registerId?`
  - `files` → `/workspace/:id/files/:fileId` (direct file viewer/editor for native files and skill outputs)
- **New destination keys:**
  - `skills` → `/workspace/:id/skills/:name?`
  - `setup` → `/workspace/:id/setup` (`?tab=scope|templates|knowledge`)
- **Single host simplification:** `AuditFileView.vue` and `WorkbenchView.vue` can eventually collapse into one workspace content host inside `WorkspaceView.vue`, since the binder rail replaces the old `file` vs. `bench` surface split.

---

## 9. Phased Rollout Plan

Each phase ships independently without a big-bang rewrite:

### Phase 1 — Binder Rail & Direct File Viewing
- Add the collapsible Engagement Binder rail to `WorkspaceView.vue`, fed by existing endpoints (`GET /files/tree`, `GET /engagement/criteria-sources`, `GET /sign-off/queue`).
- Add the header **`+ New ▾`** menu (`Import`, `New Checklist`, `New Gap Assessment`, `New RCM`, `New Markdown file`, `Run Skill`).
- Route freeform files and skill outputs directly to an inline file viewer/editor (`/files/:id`), replacing the standalone `FilesView.vue` detour.
- Remove `SectionSwitcher.vue` and the `Chain` / `Files` / `Review` links from the `EngagementRecordTab` bar.

### Phase 2 — Adaptive Overview & Starter Shapes
- Add the 5 starter shapes to `NewEngagementDialog.vue` (setting initial `criteria_sources` and starter profile on workspace creation).
- Replace the 4 record layouts (`List`, `Board`, `Phases`, `Overview`) with one adaptive `Overview` driven by active workstreams and `file_types.py`.
- Wire the backend's `GET/POST /engagement/current` into Overview and stale file banners (`"Make current"` action from `roadmap.md` §1.1).

### Phase 3 — Surface Consolidation
- Fold `CycleTab.vue` into RCM as per-matrix tabs (`Matrix` | `Cycle & Rulesets` | `Working Papers`).
- Merge `QueryTab.vue` into `DataTab.vue` (`Data` workspace).
- Combine `DataTestsTab.vue` and `DocTestsTab.vue` under one `Testing` workspace.
- Lift `SkillPanel.vue` into a dedicated `Skills` view under Toolkit.
- Build `Engagement Setup` (`Scope & Criteria` | `Templates` | `Knowledge Packs`) and remove the buried controls from `DocumentsTab.vue` and `RegistersTab.vue`.
- Convert `ChainView.vue` into a contextual traceability view launched from rows, findings, and report citations.

---

## 10. Open Design Decisions

1. **Rail ergonomics with the Assistant open:** Default rail width (~240 px) with auto-collapse to an icon/overlay toggle below ~1280 px (or when both wide data grids and the Assistant sidecar are open simultaneously).
2. **Visibility of unused Work Products:** On a Checklist or Blank engagement, hide unused sections (`APM`, `RCM`, `Testing`) completely and rely on **`+ New ▾`** to introduce them—versus showing them muted under an expandable *"Add work product"* group. Hiding keeps non-RCM engagements clean; a first-run prompt on Overview handles discoverability.
3. **Scaling many Criteria / Files:** When an engagement has many matrices, registers, or user files, cap expanded lists in the binder rail (e.g., show active/recent items + inline filter) so the rail stays scannable without losing direct access.
