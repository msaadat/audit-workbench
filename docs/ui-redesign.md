# Audit Workbench — Flexible Shell & UI Redesign

> Design proposal for reorganizing the engagement shell, navigation, and work surfaces around the file-first, multi-audit-type architecture.
> For the current backend model this shell reflects, see [architecture.md](architecture.md).
> For related open framework items (`Make current` UI, criteria generalization), see [roadmap.md](roadmap.md). Starter file sets (roadmap §1.3) are out of scope: the files an engagement holds define it.

---

## 1. Problem Statement

The backend has moved to a flexible, file-centric engagement model (`artifact_kinds.py`, `engagement_files.py`, `file_types.py`, `criteria.py`, and demand-driven execution via `/engagement/current`). Engagements are no longer limited to a single Risk & Control Matrix (RCM) controls audit—the platform now supports Requirement Registers (checklists and compliance gap assessments), multiple RCMs, freeform Markdown working files and user folders, auditor- and agent-authored skills, and standalone analytics reviews.

The frontend shell has not caught up with that architecture:

1. **Four visual skins over one rigid RCM spine.** `EngagementRecordTab.vue` offers four layouts (`List`, `Board`, `Phases`, `Overview`), but all four render the exact same 14-row `_SPINE` from `backend/app/engagement_record.py` (`Sources → Document analyses → Analysis library → Audit planning memorandum → Cycle design → Risk and control matrix → Requirement registers → Test programme → Fieldwork results → Control conclusions → Working papers → Findings register → Report → Verification`). On a checklist audit, compliance gap assessment, or EDA review, most of those stages do not apply, yet they dominate the landing screen while `Requirement registers` remains hidden until one already exists.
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
2. **One mental model: the Engagement Binder, in one left pane.** Every input, structured work product, register, freeform working file, and skill output lives in one coherent binder tree, and that tree is the only navigation: no top tabs, no header dropdown, no second index on a landing page. Clicking any item opens its viewer directly in the main canvas.
3. **Two kinds of content: the auditee's and the auditor's.** Engagement content falls into exactly two sections: `Sources` (what the auditee provided) and `Workpapers` (everything the audit team or the agent prepared, freeform files included under `Other`). Cross-cutting status (`Overview`, `Review`) and configuration (`Skills`, `Engagement Setup`) sit above and below them, so no item belongs to two sections.
4. **The files define the engagement.** There is no engagement type to choose and none stored. What an engagement is follows from the files it holds: a register makes it a checklist or gap assessment, a matrix makes it a controls audit, tables and memos with nothing else make it a data review. Every kind of work product still has its heading in the rail whether or not a file of it exists: an empty heading says so (`none`) and carries its own **`+ Add`**, so the auditor can always see what the engagement could hold and add it where it belongs. The header's **`+ New`** offers the same additions from anywhere, and the rail and Overview include a new file immediately.
5. **Preserve the calm, human-gated aesthetic.** Keep the single 44 px `AppHeader`, local-first speed, and explicit per-act human sign-off. Keep one assistant chat: docked under the status on Overview, the right-side collapsible `AssistantPanel` drawer on every other page (Section 5.4).

---

## 3. Target Shell Layout

The shell is one **collapsible left Engagement Binder rail** (~230–250 px, collapsible to a slim toggle when reading wide grids or reports) paired with the existing `AppHeader` and right-side `AssistantPanel` drawer (on Overview the chat is docked in the page instead; Section 5.4). The rail is the only navigation in the engagement.

The rail has two content sections. **Sources** is the auditee's material — what was received, never authored by the audit team. **Workpapers** is everything the audit team or the agent prepared, from the memorandum to the report, ending in **Other** for the team's own files and skill outputs. Every item appears in exactly one of them.

The example below is a gap-assessment engagement that holds no memorandum, matrix or tests yet: those headings are still drawn, muted, each with its own `+ Add`.

```text
+-----------------------------------------------------------------------------------+
| [✓] Engagement Name / Current Item                    [+ New v] [Assistant]  [⋮]  |
+--------------------------+-----------------------------------------+--------------+
|  Pulse                   |                                         |              |
|  • Overview              |                                         |  Assistant   |
|  • Review           (4)  |                                         |  Sidecar     |
|                          |           Active Work Surface           |  (collapsible|
|  Sources                 |                                         |   drawer)    |
|  • Documents        (84) |  • Structured files open their rich     |              |
|  • Data             (25) |    viewer directly (Documents, Data,    |              |
|                          |    RCM, Register, Findings, Report)     |              |
|  Workpapers              |  • Other files & skill outputs open     |              |
|  • Planning memorandum   |    inline in the file viewer            |              |
|      none        + Add   |  • An empty heading opens its empty     |              |
|  • Data analysis     (3) |    state: what the workpaper is, what   |              |
|  • Criteria              |    it is made from, and the ways to     |              |
|    Risk & control matrix |    add one                              |              |
|      none        + Add   |  • Contextual lenses (Trace / Chain)    |              |
|    Requirement registers |    open from rows, findings, citations  |              |
|    ├ ISO 27001 gap  (48) |                                         |              |
|    └ + Add               |                                         |              |
|  • Testing               |                                         |              |
|      none        + Add   |                                         |              |
|  • Findings          (6) |                                         |              |
|  • Draft report          |                                         |              |
|      none        + Add   |                                         |              |
|  • Other                 |                                         |              |
|    v Working files/      |                                         |              |
|      └ Walkthrough.md    |                                         |              |
|    > Skill outputs/      |                                         |              |
|    + Add file or folder  |                                         |              |
|--------------------------+                                         |              |
|  Toolkit & setup         |                                         |              |
|  • Skills            (6) |                                         |              |
|  • Engagement setup      |                                         |              |
+--------------------------+-----------------------------------------+--------------+
```

**Empty headings.** A heading whose kind has no file yet stays in the rail, muted, reading `none` with a `+ Add`. Clicking the heading opens its empty state in the canvas: one sentence on what the work product is, what it is drafted from (e.g. the matrix is drafted from the memorandum and the documents read), and the ways to add one (draft it with the agent, import a workbook, or start by hand). `+ Add` offers the same choices inline. A heading with files lists them and keeps its `+ Add` as the last child where more than one file of the kind is allowed (matrices, registers, memos, reports).

### Top Bar (`AppHeader.vue`)
- **Left:** Brand mark → All engagements → Engagement name (opens `Overview`) → Current item crumb (e.g., `Workpapers > Criteria > ISO 27001 gap`, or `Workpapers > Other > Walkthrough.md`).
- **Retires `SectionSwitcher.vue`:** The binder rail makes the hidden 16-item dropdown redundant; the header holds no navigation besides the crumb. On narrow screens or when the rail is collapsed, a single rail-toggle button on the left reopens the binder as an overlay.
- **Right:**
  - **`+ New ▾`** quick-create menu (consistent entry point across every audit type): Import files/folders, New Checklist, New Gap Assessment, New RCM, New Data/Document Test, New Markdown file, Run Skill.
  - **`Assistant`** toggle (unchanged teleported state button: idle / working / needs you). Hidden on Overview, where the chat is docked.
  - **`⋮` kebab** (Theme, Presentation size, Vision profile, Diagnostics, About, Account).

---

## 4. Information Architecture — Four Zones

### 4.1 Pulse (Always Present)
Cross-cutting views that answer *"where does this engagement stand, and what needs a human?"*
- **Overview:** Single adaptive engagement home (see Section 5).
- **Review (with live badge count):** The unified human sign-off inbox (`ReviewQueue.vue`) covering all six sign-off acts in `sign_off.ACTS` (RCM rows reviewed, findings confirmed for reporting, cycle rulesets approved, document analyses reviewed, free files signed off, skills accepted). Pinning it at the top of the rail with a count makes human-gating first-class rather than a hidden link.

### 4.2 Sources (The Auditee's Material)
What the auditee provided: received, read and explored, never authored by the audit team.
- **Documents:** Document inventory, extraction, classification, readings, evidence type schemas/vocabulary, and document Q&A. A document's reading is about that document, so it stays inside the document's viewer rather than becoming a workpaper.
- **Data:** Unified tabular workbench combining `Source tables` (`DataTab.vue` — profiling, preview, joins, table validation) and interactive `Query` (`QueryTab.vue`). Both already stay mounted together in `WorkbenchView.vue`; unifying them eliminates a stray top-level destination. Query is a lens on the auditee's tables; what the auditor saves from it (an analysis) is a workpaper.

Both headings are always drawn; empty, they read `(0)` and offer *Import*.

### 4.3 Workpapers (Fixed Headings, Dynamic Contents)
Everything the audit team or the agent prepared. The headings are the same on every engagement; what sits under each is driven by what actually exists in `engagement_files` and `criteria-sources`. A heading with nothing under it is drawn empty with `+ Add` (Section 3), never hidden:
- **Planning memorandum:** The APM once drafted or written; empty until then, offering *Draft with the agent* or *Write by hand*.
- **Data analysis:** EDA memos by name (one per scope of tables) and the saved analyses and profiling procedures behind them (`AnalysisTab.vue`). Empty, it offers *Run data analysis* once tables exist.
- **Criteria:** Two fixed sub-headings, each listing its files *by name*, uniting RCMs and Requirement Registers under one clear concept:
  - **Risk and control matrix:** Each RCM (e.g., `Main RCM`, plus any additional matrices from `rcm_files.py`). Inside an RCM view, sub-tabs hold `Matrix` | `Cycle & Rulesets` | `Working Papers`. Empty, it offers *Draft*, *Import workbook* or *Start by hand*.
  - **Requirement registers:** Each register (e.g., `Branch Visit Checklist`, `ISO 27001 Gap Assessment`) directly addressable in the rail—no need to open an opaque "Requirement registers" container first. Empty, it offers *New checklist*, *Gap assessment from a regulation*, *Checklist from a document* or *Import workbook*.
- **Testing:** Unified testing hub (`Data tests` | `Document tests` tabs with a shared status/coverage header). Empty on engagements with no tests (e.g., pure manual checklist or pure EDA review); its empty state says tests are written against criteria and points to them when none exist.
- **Findings:** Findings register and consolidation triage (`FindingsTab.vue`), already criteria-agnostic. Empty, it offers *New finding*.
- **Report(s):** Draft audit report (`ReportView.vue`), naturally extensible to multiple report files per engagement (`roadmap.md` §1.3). Empty, it offers *Draft report*.
- **Other:** The team's own files and everything no heading above holds — replacing the standalone `FilesView.vue` tree detour:
  - The person's folders (`Working files/`, `Skill outputs/`, custom folders) with create/rename/delete folder, drag-to-move, upload Markdown/text/JSON, and `+ Add file or folder`.
  - Selecting a freeform Markdown file, uploaded file, or skill output opens a clean **File Viewer/Editor** directly in the main canvas—with its provenance, coverage notice (`complete` / pages withheld), folder selector, and sign-off bar.
  - Structured workpapers (APM, memos, RCM, registers, findings, report) are never repeated here: each has exactly one place, under its own heading.

### 4.4 Toolkit & Setup (Pinned at Bottom of Rail)
Gives all engagement-level tools and configuration one predictable home:
- **Skills:** First-class view for browsing, running, authoring, editing, and accepting workspace and reusable skills (lifted out of the hidden `Files/Skills` folder).
- **Engagement Setup:** Consolidates three currently scattered settings into one tabbed page:
  1. **Scope & Criteria:** Engagement brief (entity, period), agent execution mode, and the `CriteriaSources` selector (which RCMs/registers feed Findings and the Report).
  2. **Templates:** Unified editor for the workspace Markdown templates in `templates_store.TEMPLATE_NAMES` (`apm`, `rcm`, `rcm_controls`, `rcm_attributes`, `interview`, `workpaper`, `report`, `finding`). Only `apm`, `finding` and `report` have an editor today; the rest are editable nowhere in the UI. Individual pages (`ApmView`, `FindingsTab`, `ReportView`) keep a lightweight *"Edit template"* shortcut linking straight to the matching tab.
  3. **Knowledge Packs:** Upload, inspect, and search firm methodology / knowledge packs (moved out of `DocumentsTab.vue`'s overflow menu).

---

## 5. Overview (Replacing the 4 Record Layouts)

`List`, `Board`, `Phases`, and `Overview` in `EngagementRecordTab.vue` collapse into **one Overview** that works the same way for controls audits, checklists, gap assessments, EDA reviews, and freeform workspaces, because it is drawn from the rail's own headings rather than from a fixed stage list.

It is laid out like a coding agent's home: **the engagement's status on top, the assistant's conversation below it**, with the composer at the bottom. The status answers *what needs a person* and *how far along each workpaper is*; the conversation is how most of that work gets done, so the two share one page. The rail says *where* everything is; the status says *how it stands*, in the rail's order and with the rail's headings, so the two never disagree. Its rows are status, not a second index: each opens its workpaper, but nothing is reachable only from here.

States are the five of `ui/UiStateIcon.vue`: ✓ done · ◉ next · ! needs attention · ⊘ waiting · ○ not started. `[[ ]]` marks the screen's one filled button.

### 5.1 Before Any Conversation (a controls audit, mid-fieldwork)

The status is shown in full above an empty chat and its composer.

```text
+------------------------------------------------------------------------------------------------------+
| [✓] Treasury FY25 / Overview                                                         [+ New v]  [⋮]  |
+------------+-----------------------------------------------------------------------------------------+
|  (rail)    |  Treasury FY25 · Acme Bank plc · 1 Jan – 31 Dec 2025              All runs →   Brief ✎  |
|            |                                                                                         |
|            |  Needs a person (4)                         Out of date (2)                             |
|            |    Confirm F-04 for reporting        →       Main RCM · memorandum edited               |
|            |    Approve cycle ruleset v3          →       Draft report · 2 findings since            |
|            |    Review RCM row R-07 (changed)     →         [Preview]  [Make current]                |
|            |    Open review (4)                   →                                                  |
|            |                                                                                         |
|            |  Workpapers                                                                             |
|            |  ✓ Planning memorandum    Drafted 10 Nov · edited 12 Nov                           →    |
|            |  ✓ Data analysis          2 memos · 24 procedures · 6 flagged rows                 →    |
|            |  ! Main RCM               32 rows · 20 concluded · 12 not tested                   →    |
|            |                           ██████████████░░░░░░░░  14 effective · 4 exceptions           |
|            |                                                   2 no control                          |
|            |  ○ Requirement registers  none                                                 + Add    |
|            |  ◉ Testing                54 tests · 40 run · 6 with exceptions                    →    |
|            |  ⊘ Findings               6 · 3 confirmed · 3 draft · 1 grouping to decide         →    |
|            |  ! Draft report           Out of date: 2 confirmed findings not in it              →    |
|            |    Other                  3 files · 1 awaiting sign-off                            →    |
|            |  Sources                  84 documents (12 not read) · 25 tables (2 not profiled)  →    |
|            |                                                                                         |
|            |  ─ Assistant · Engagement questions ▾ · + New chat ─────────────────────────────────────|
|            |                                                                                         |
|            |    (no messages yet in this chat)                                                       |
|            |                                                                                         |
|            |    Suggested:  [Run the 14 untested tests]  [Why is R-07 failing?]                      |
|            |  ┌────────────────────────────────────────────────────────────────────────────────────┐ |
|            |  │ Ask about the engagement, or tell the agent what to do…                            │ |
|            |  │                                                                                    │ |
|            |  │ @ Attach   Mode: Ask first ▾   Looking at: whole engagement          [[Send]]      │ |
|            |  └────────────────────────────────────────────────────────────────────────────────────┘ |
+------------+-----------------------------------------------------------------------------------------+
```

### 5.2 During a Conversation, With a Run in Flight

Once the chat has messages the status collapses to one strip, which *Show status* expands again. The run is a card in the transcript, carrying its progress and anything it waits on; the strip only says `Running 6/14`.

```text
+------------------------------------------------------------------------------------------------------+
| [✓] Treasury FY25 / Overview                                                         [+ New v]  [⋮]  |
+------------+-----------------------------------------------------------------------------------------+
|  (rail)    |  ◉ Testing next · ! 2 out of date · 4 need a person · Running 6/14     Show status ▾    |
|            |  ────────────────────────────────────────────────────────────────────────────────────── |
|            |                                                                                         |
|            |    You   Run the tests for the rows that haven't been tested.                           |
|            |                                                                                         |
|            |    Agent Planning a run over 12 RCM rows (14 tests) — 3 rows have no test yet,          |
|            |          I'll write those first.                                                        |
|            |                                                                                         |
|            |    ┌──────────────────────────────────────────────────────────────────────────────────┐ |
|            |    │ Run · Write and run tests                          6 of 14 units · 4:12          │ |
|            |    │ ████████████░░░░░░░░░░░░  Writing tests for R-07 … R-12                          │ |
|            |    │ ! Waiting for you: approve cycle ruleset v3                                      │ |
|            |    │   2 new assertions between Payment voucher and Bank statement                    │ |
|            |    │                                       [View rules]   [Reject]   [[Approve]]      │ |
|            |    └──────────────────────────────────────────────────────────────────────────────────┘ |
|            |                                                                                         |
|            |    Agent While you decide: R-07's data test flagged 3 payments above 50k                |
|            |          with one approver — PV-2025-007, -019, -031. Open exceptions →                 |
|            |                                                                                         |
|            |  ┌────────────────────────────────────────────────────────────────────────────────────┐ |
|            |  │ Reply, or ask something else…                                                      │ |
|            |  │                                                                                    │ |
|            |  │ @ Attach   Mode: Ask first ▾   Looking at: whole engagement   [Stop run]  [Send]   │ |
|            |  └────────────────────────────────────────────────────────────────────────────────────┘ |
+------------+-----------------------------------------------------------------------------------------+
```

### 5.3 Only Sources So Far

Every Workpapers heading is still drawn, each with `+ Add`. The next step is reading what came in, offered as a suggestion.

```text
|  Workpapers                                                                             |
|  ○ Planning memorandum    none                                                 + Add    |
|  ○ Data analysis          none                                                 + Add    |
|  ○ Risk & control matrix  none                                                 + Add    |
|  ○ Requirement registers  none                                                 + Add    |
|  ⊘ Testing                none · written against criteria                               |
|  ⊘ Findings               none                                                          |
|  ⊘ Draft report           none                                                          |
|    Other                  none                                                 + Add    |
|  ◉ Sources                84 documents, none read yet · 25 tables, not profiled         |
|                                                                                         |
|  ─ Assistant · New chat ────────────────────────────────────────────────────────────────|
|                                                                                         |
|    Suggested:  [Read the 84 documents]  [Profile the 25 tables]  [What did we receive?] |
|  ┌────────────────────────────────────────────────────────────────────────────────────┐ |
|  │ Ask about the engagement, or tell the agent what to do…                            │ |
|  │                                                                                    │ |
|  │ @ Attach   Mode: Ask first ▾   Looking at: whole engagement          [[Send]]      │ |
|  └────────────────────────────────────────────────────────────────────────────────────┘ |
```

### 5.4 The Assistant on Overview

- **One chat, two placements.** On Overview the chat is docked at the bottom of the page; on every other page it is the right-side `AssistantPanel` drawer, so a question can still be asked about the row or document in front of the auditor. Both placements show the same chat and the same state (`useAssistantChat.ts`), and never at once: on Overview the header's `Assistant` toggle is hidden, and navigating to Overview with the drawer open closes the drawer and continues the conversation docked.
- **The status gives way to the conversation.** Before any message the status is shown in full (5.1). Once the open chat has messages it collapses to one strip — the next step, how many workpapers are out of date, how many items need a person, and a running run — and *Show status* expands it over the transcript.
- **A run lives in the conversation.** Its progress, approval batches and questions are the run card in the transcript; the strip only names it. There is no separate run band, so a run's progress is drawn in one place.
- **The next step is a suggestion.** Suggestions above the composer are derived from the same state as the rows (the `next` workpaper first, then open questions such as a failing criterion). Clicking one sends it as a message, so the agent plans the run and asks where it should. *Make current* stays a direct button: it runs exactly the files it names.
- **One filled button.** Before a conversation that is *Send*; while a run waits on the auditor it is the pending approval in the run card.
- **Chats.** The divider over the transcript picks between the engagement's chats (`Engagement questions ▾ · + New chat`), the list the drawer's header holds today.
- **Grounding.** The composer says what it is looking at: on Overview the whole engagement, in the drawer the page in front of the auditor (e.g. `R-07`).

### 5.5 How the Status Is Composed

- **The two panes lead.**
  - *Needs a person* is the first four items of the review queue (`sign_off.queue`), changed records first, with a link to `Review` for the rest.
  - *Out of date* lists stale workpapers with what made each one stale. *Make current* runs `/engagement/current` on exactly those files; *Preview* shows its plan first (`GET`).
  - A pane with nothing in it shrinks to one line ("Nothing awaits a person").
- **One row per Workpapers heading, in rail order:** a state, one line of counts in that workpaper's own words, and a link to it.
  - Criteria rows carry a bar, because how much is concluded is their real measure of progress. A register row reads e.g. "48 requirements · 30 covered · 10 partly · 8 gap".
  - An empty heading reads `none` with `+ Add`, as in the rail.
  - `Other` has no state: it is never a stage.
- **Exactly one state on the page is "next"**, and it leads the suggestions above the composer.
- **Sources is one line:** what came in, and what has not been read or profiled yet.
- **Run history** is the transcript's run cards and *All runs* in the status header, which replaces the record's footer (status, attempts, duration and tokens per run).

### 5.6 What It Needs

- **Already there:** the review queue (`GET /sign-off/queue`), the matrix roll-up and criteria results (`criteria.py`), test and finding counts, run history (`engagement_record`), and durable chats with run cards (`assistant_chats.py`, `useAssistantChat.ts`).
- **Missing:**
  - **Per-file currency.** `/engagement/current` takes the file ids to make current, but nothing serves *which* files are stale: `/files/tree` items carry sign-off state, not currency. The Out of date pane needs `artifact_currency` per file on the tree, or an endpoint of its own.
  - **One state and summary per Workpapers heading, derived from the files present.** This replaces the fixed controls-audit `_SPINE` in `engagement_record.py`. The home card (`WorkspaceProgress.vue`) should read the same derivation, so the two never state different progress.
  - **A wide transcript.** The transcript, run cards and approval batches are drawn for a narrow drawer today; docked, they need a full-width layout. The rest of `AssistantPanel` is width-agnostic.
- **The cost is height.** Status and transcript compete for one viewport; on a laptop screen the expanded status pushes the conversation down. The collapse in 5.2 is what makes the shared page work, and is not optional.

---

## 6. Complete Surface Consolidation Map

| Current Surface / Hidden Control | Proposed Home | Notes |
|---|---|---|
| `EngagementRecordTab.vue` (`List` / `Board` / `Phases` / `Overview`) | **Overview** (single adaptive view) | Eliminates 3 redundant layout components (`RecordBoardView`, `RecordPhasesView`, `RecordOverviewView`). |
| `SectionSwitcher.vue` (16-item header dropdown) | **Binder Rail** (collapsible left sidebar) | Removes hidden navigation; rail toggle handles narrow viewports. |
| `FilesView.vue` (standalone page with "Open in X" detour) | **Workpapers → Other** + direct `/files/:id` viewer | Structured files open their own pages directly; freeform files & skill outputs open inline. |
| `CycleTab.vue` (top-level page) | Sub-tab inside **RCM** (`Matrix` \| `Cycle & Rulesets` \| `Working Papers`) | Aligns with `artifact_kinds.py` (`cycle_ruleset` is a member of `rcm`). |
| `RegistersTab.vue` + `"Gap assessment"` button in `DocumentsTab.vue` | Individual registers under **Criteria** + `+ New → Checklist / Gap assessment` | Keep a contextual *"Assess regulation"* / *"Create checklist"* action on `regulation` documents in `DocumentsTab.vue`, routing directly to the created register. |
| `DataTab.vue` + `QueryTab.vue` | Unified **Sources → Data** workspace (`Tables & Profile` \| `Query` \| `Validation`) | Keeps both mounted in one host; removes a standalone top-level route. |
| `AnalysisTab.vue` (bench section beside the auditee's tables) | **Workpapers → Data analysis** | Saved analyses and EDA memos are the auditor's work, not the auditee's material. |
| `DataTestsTab.vue` + `DocTestsTab.vue` | Unified **Testing** workspace (`Data tests` \| `Document tests`) | Shared status/coverage header; ready for non-RCM criteria testing (`roadmap.md` §1.2). |
| `ChainView.vue` (stray link on Record bar & Switcher) | Contextual **Traceability lens** (drawer or sub-view) | Opened from an RCM row, a Finding, or a Report citation (`roadmap.md` §3 Evidence trace view). |
| `SkillPanel.vue` (buried under `Files/Skills`) | **Skills** under Toolkit + `+ New → Run skill` | First-class access across all engagement types. |
| `CriteriaSources.vue` (buried in Registers) | **Engagement Setup → Scope & Criteria** | Also surfaced as a quick link from Overview and Report when criteria are undeclared. |
| `Methodology knowledge` (buried in Documents overflow) | **Engagement Setup → Knowledge Packs** | Engagement-wide visibility rather than hidden inside Documents. |
| 3 Template dialogs (`ApmView`, `FindingsTab`, `ReportView`) | **Engagement Setup → Templates** | Retain lightweight *"Edit template"* deep links on each authoring page. |
| `AssistantPanel.vue` (right drawer on every page) | **Docked in Overview** under the status; the drawer everywhere else | One chat in either place, never both at once (Section 5.4). |

---

## 7. Routing & Navigation Contract Impact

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

## 8. Phased Rollout Plan

Each phase ships independently without a big-bang rewrite:

### Phase 1 — Binder Rail & Direct File Viewing
- Add the collapsible Engagement Binder rail to `WorkspaceView.vue`, fed by existing endpoints (`GET /files/tree`, `GET /engagement/criteria-sources`, `GET /sign-off/queue`).
- Draw every work-product heading on every engagement, with an empty state and `+ Add` where no file of the kind exists (Section 3).
- Add the header **`+ New ▾`** menu (`Import`, `New Checklist`, `New Gap Assessment`, `New RCM`, `New Markdown file`, `Run Skill`).
- Route freeform files and skill outputs (Workpapers → Other) directly to an inline file viewer/editor (`/files/:id`), replacing the standalone `FilesView.vue` detour.
- Remove `SectionSwitcher.vue` and the `Chain` / `Files` / `Review` links from the `EngagementRecordTab` bar.

### Phase 2 — Overview
- Replace the 4 record layouts (`List`, `Board`, `Phases`, `Overview`) with the one `Overview` of Section 5: one row per Workpapers heading, its state and summary derived from the files present and `file_types.py` (backend: replace the fixed `_SPINE` in `engagement_record.py` with that derivation, and have the home card read it too).
- Dock the assistant chat under the status on Overview: the collapsing status strip, suggestions above the composer, run cards as the only run progress, and a full-width layout for the transcript, run cards and approval batches.
- Serve per-file currency (`artifact_currency`) with `/files/tree`, then wire `GET/POST /engagement/current` into Overview and stale file banners (`"Make current"` action from `roadmap.md` §1.1).

### Phase 3 — Surface Consolidation
- Fold `CycleTab.vue` into RCM as per-matrix tabs (`Matrix` | `Cycle & Rulesets` | `Working Papers`).
- Merge `QueryTab.vue` into `DataTab.vue` (`Data` workspace).
- Combine `DataTestsTab.vue` and `DocTestsTab.vue` under one `Testing` workspace.
- Lift `SkillPanel.vue` into a dedicated `Skills` view under Toolkit.
- Build `Engagement Setup` (`Scope & Criteria` | `Templates` | `Knowledge Packs`) and remove the buried controls from `DocumentsTab.vue` and `RegistersTab.vue`.
- Convert `ChainView.vue` into a contextual traceability view launched from rows, findings, and report citations.

---

## 9. Open Design Decisions

1. **Rail ergonomics with the Assistant open:** Default rail width (~240 px) with auto-collapse to an icon/overlay toggle below ~1280 px (or when both wide data grids and the Assistant sidecar are open simultaneously).
2. **Scaling many Criteria / Other files:** When an engagement has many matrices, registers, memos, or files under Other, cap expanded lists in the binder rail (e.g., show active/recent items + inline filter) so the rail stays scannable without losing direct access.
