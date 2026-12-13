# Audit Workbench — Flexible Shell & UI Redesign

> Design proposal for reorganizing the engagement shell, navigation, and work surfaces around the file-first, multi-audit-type architecture.
> For the current backend model this shell reflects, see [architecture.md](architecture.md).
> For related open framework items (`Make current` UI, criteria generalization), see [roadmap.md](roadmap.md). Starter file sets (roadmap §1.3) are out of scope: the files an engagement holds define it.

---

## Shared Files browser (implemented)

Both layouts use `FilesView.vue` at `/workspace/:id/files`. Both the classic switcher and the Binder rail list **Files** once — consolidating imported source documents and auditor working files into one browser (`All` | `Source documents` | `Working files`). Structured workpapers open in their own viewers. Annual audit plans keep their document-only view.

- Typing filters names. **Search inside** uses document retrieval for sources and case-insensitive literal matching for working files. The latter returns one excerpt per matching file, up to ten files, and reports truncation.
- **Add** imports sources, creates a working note, uploads a working file or creates a folder. The All view asks where to put dropped Markdown and plain text. JSON goes to working files. Other inputs follow normal intake. The two filtered lists use their own drop destination.
- Source documents open directly in the reader. Working files keep their editor, folders and sign-off. Reviewing a source reading remains a separate act.

## 1. Original Problem Statement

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
   - **Templates** (`apm`, `finding`, `report`) are split into three separate dialogs across `ApmView.vue`, `FindingsTab.vue`, and `ReportView.vue`, while the remaining five templates in `templates_store.py` have no editor at all.
   - **Cycle design & rulesets** sit as a top-level destination (`CycleTab.vue`) even though `artifact_kinds.py` already models cycle and rulesets as *members of each RCM file*.
   - **`Files` is a detour page.** Clicking a structured artifact in `FilesView.vue` shows a metadata/sign-off card with an "Open in X" link instead of opening the artifact directly.
   - **Engagement creation assumes an RCM audit.** `NewEngagementDialog.vue` still renders a 20-step `"Here's what I'd do"` controls-audit plan preview for every new engagement.

---

## 2. Design Principles

1. **Reflect what *this* engagement actually holds.** Navigation and the landing page are derived from the workspace's files (`GET /files/tree`), declared criteria (`criteria-sources`), and file graph (`file_types.py`)—never from a single hardcoded controls-audit checklist.
2. **One mental model: the Engagement Binder, in one left pane.** Every input, structured work product, register, freeform working file, and skill output lives in one coherent binder tree, and that tree is the only navigation: no top tabs, no header dropdown, no second index on a landing page. Clicking any item opens its viewer directly in the main canvas.
3. **Two kinds of content: the auditee's and the auditor's.** Engagement content falls into exactly two sections: `Sources` (what the auditee provided) and `Workpapers` (everything the audit team or the agent prepared, freeform files included under `Working files`). Cross-cutting status (`Overview`, `Review`) and configuration (`Skills`, `Engagement Setup`) sit above and below them, so no item belongs to two sections.
4. **The files define the engagement.** There is no engagement type to choose and none stored. What an engagement is follows from the files it holds: a register makes it a checklist or gap assessment, a matrix makes it a controls audit, tables and memos with nothing else make it a data review. Every kind of work product keeps its heading in the rail whether or not a file of it exists: an empty heading stays muted on one row with an inline **`+`**, so the auditor can always see what the engagement could hold and add it where it belongs. The header's **`+ New`** offers the same additions from anywhere, and the rail and Overview include a new file immediately.
5. **Show state with icons and figures, not prose.** Let state icons (`✓` `◉` `!` `⊘` `○`) and bare counts carry status instead of explanatory phrases. Keep staleness (`artifact_currency`) in the backend and surface it only locally on affected workpaper views (e.g., Main RCM or Draft Report), not as global noise on Overview or the rail.
6. **Preserve the calm, human-gated aesthetic.** Keep the single 44 px `AppHeader`, local-first speed, and explicit per-act human sign-off. Keep one assistant chat: docked under the status on Overview, the right-side collapsible `AssistantPanel` drawer on every other page (Section 5.4).

---

## 3. Target Shell Layout

The shell is one **collapsible left Engagement Binder rail** (~230–250 px, collapsible to a slim toggle when reading wide grids or reports) paired with the existing `AppHeader` and right-side `AssistantPanel` drawer (on Overview the chat is docked in the page instead; Section 5.4). The rail is the only navigation in the engagement.

The rail has two content sections. **Sources** is the auditee's material — what was received, never authored by the audit team. **Workpapers** is everything the audit team or the agent prepared, from the memorandum to the report, ending in **Working files** for the team's own files and skill outputs. Every item appears in exactly one of them.

The example below is a gap-assessment engagement that holds no memorandum, matrix, tests, or report yet: empty headings stay on a single muted row with an inline `+` so the whole binder fits cleanly without unnecessary scrolling.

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
|  Workpapers              |  • Notes and skill outputs open         |              |
|  • Planning memo      +  |    inline in the file viewer            |              |
|  • Data analysis    (3)  |  • Clicking an empty heading opens its  |              |
|  • Criteria              |    empty state: what the workpaper is,  |              |
|    Risk & control     +  |    what it is made from, and how to     |              |
|    Registers          +  |    add one                              |              |
|    └ ISO 27001 gap (48)  |  • Contextual lenses (Trace / Chain)    |              |
|  • Testing            +  |    open from rows, findings, citations  |              |
|  • Findings         (6)  |                                         |              |
|  • Draft report       +  |                                         |              |
|  • Working files      +  |                                         |              |
|    ├ Walkthrough.md      |                                         |              |
|    └ Year-end totals     |                                         |              |
|--------------------------+                                         |              |
|  Toolkit & setup         |                                         |              |
|  • Skills           (6)  |                                         |              |
|  • Engagement setup      |                                         |              |
+--------------------------+-----------------------------------------+--------------+
```

**Single-row empty headings.** A heading whose kind has no file yet stays in the rail on **one muted row** with a trailing `+`. Clicking the heading opens its empty state in the canvas (one sentence on what the workpaper is, what it is drafted from, and the ways to add one: draft with the agent, import, or start by hand). Clicking `+` offers the same choices inline, using the exact same flows as the header's `+ New ▾`. Multi-file headings (`Risk & control`, `Registers`, `Data analysis`, `Working files`) keep their inline `+` once populated so another file can be added without an extra footer row.

### Top Bar (`AppHeader.vue`)
- **Left:** Brand mark → All engagements → Engagement name (opens `Overview`) → Current item crumb (e.g., `Workpapers > Criteria > ISO 27001 gap`, or `Workpapers > Working files > Walkthrough.md`).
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
What the auditee provided: received, read, and explored, never authored by the audit team.
- **Documents:** Document inventory, extraction, classification, readings, evidence type schemas/vocabulary, and document Q&A. A document's reading is about that document, so it stays inside the document's viewer rather than becoming a workpaper.
- **Data:** Unified tabular workbench combining `Source tables` (`DataTab.vue` — profiling, preview, joins, table validation) and interactive `Query` (`QueryTab.vue`). Both already stay mounted together in `WorkbenchView.vue`; unifying them eliminates a stray top-level destination. Query is a lens on the auditee's tables; what the auditor saves from it (an analysis) is a workpaper.

Both headings are always drawn; empty, they show `+` / `(0)` and offer *Import*.

### 4.3 Workpapers (Fixed Headings, Dynamic Contents)
Everything the audit team or the agent prepared. The headings are the same on every engagement; what sits under each is driven by what actually exists in `engagement_files` and `criteria-sources`. Empty headings stay muted on one row with `+` (Section 3), never hidden:
- **Planning memorandum:** The APM once drafted or written; empty until then, offering *Draft with the agent* or *Write by hand*.
- **Data analysis:** EDA memos by name (one per scope of tables) and the saved analyses and profiling procedures behind them (`AnalysisTab.vue`). Empty, it offers *Run data analysis* once tables exist.
- **Criteria:** Two fixed sub-headings, each listing its files *by name*, uniting RCMs and Requirement Registers under one clear concept:
  - **Risk & control matrix:** Each RCM (e.g., `Main RCM`, plus any additional matrices from `rcm_files.py`). Inside an RCM view, sub-tabs hold `Matrix` | `Cycle & Rulesets` | `Working Papers`. Empty, it offers *Draft*, *Import workbook*, or *Start by hand*.
  - **Requirement registers:** Each register (e.g., `Branch Visit Checklist`, `ISO 27001 Gap Assessment`) directly addressable in the rail—no need to open an opaque "Requirement registers" container first. Empty, it offers *New checklist*, *Gap assessment from a regulation*, *Checklist from a document*, or *Import workbook*.
- **Testing:** Unified testing hub (`Data tests` | `Document tests` tabs with a shared status/coverage header). Empty on engagements with no tests (e.g., pure manual checklist or pure EDA review); its empty state explains that tests are written against criteria and points to them when none exist.
- **Findings:** Findings register and consolidation triage (`FindingsTab.vue`), already criteria-agnostic. Empty, it offers *New finding*.
- **Report(s):** Draft audit report (`ReportView.vue`), naturally extensible to multiple report files per engagement (`roadmap.md` §1.3). Empty, it offers *Draft report*.
- **Working files** opens the team's own files and skill outputs.
  - Notes, uploads and generated results share one default folder. People can create, rename or remove custom folders, drag files between them and upload Markdown, text or JSON.
  - Selecting a freeform Markdown file, uploaded file, or skill output opens a clean **File Viewer/Editor** directly in the main canvas—with its provenance, coverage notice (`complete` / pages withheld), folder selector, and sign-off bar.
  - Structured workpapers (APM, memos, RCM, registers, findings, report) are never repeated here: each has exactly one place, under its own heading.

### 4.4 Toolkit & Setup (Pinned at Bottom of Rail)
Gives all engagement-level tools and configuration one predictable home:
- **Skills:** First-class view for browsing, running, authoring, editing, and accepting workspace and reusable skills (lifted out of the hidden `Files/Skills` folder).
- **Engagement Setup:** Consolidates three currently scattered settings into one tabbed page:
  1. **Scope & Criteria:** Engagement brief (entity, period), agent execution mode, and the `CriteriaSources` selector (which RCMs/registers feed Findings and the Report).
  2. **Templates:** Unified editor for all workspace Markdown templates in `templates_store.TEMPLATE_NAMES` (`apm`, `rcm`, `rcm_controls`, `rcm_attributes`, `interview`, `workpaper`, `report`, `finding`). Individual pages (`ApmView`, `FindingsTab`, `ReportView`) keep a lightweight *"Edit template"* shortcut linking straight to the matching tab.
  3. **Knowledge Packs:** Upload, inspect, and search firm methodology / knowledge packs (moved out of `DocumentsTab.vue`'s overflow menu).

---

## 5. Overview (Replacing the 4 Record Layouts)

`List`, `Board`, `Phases`, and `Overview` in `EngagementRecordTab.vue` collapse into **one Overview** that works the same way for controls audits, checklists, gap assessments, EDA reviews, and freeform workspaces, because it is drawn from the rail's own headings in the rail's exact order (`Sources` → `Workpapers`) rather than from a fixed stage list.

It is laid out like a coding agent's home: **the engagement's status on top, the assistant's conversation below it**, with the composer at the bottom. Status stays terse—state icons and counts carry the meaning rather than prose—and staleness is kept off Overview and surfaced locally on affected workpaper pages (e.g., Main RCM) where it is actionable.

States are the five of `ui/UiStateIcon.vue`: `✓` done · `◉` next · `!` needs attention · `⊘` waiting · `○` not started. `[[ ]]` marks the screen's one filled button.

### 5.1 On Arrival (a controls audit, mid-fieldwork)

Status opens expanded on arrival (even if an earlier chat already has messages), sitting cleanly above the docked chat and composer.

```text
+------------------------------------------------------------------------------------------------------+
| [✓] Treasury FY25 / Overview                                                         [+ New v]  [⋮]  |
+------------+-----------------------------------------------------------------------------------------+
|  (rail)    |  Treasury FY25 · Acme Bank plc · 1 Jan – 31 Dec 2025              All runs →   Brief ✎  |
|            |                                                                                         |
|            |  Needs a person (4)                                                         Review all →|
|            |    Confirm F-04 for reporting                                                       →   |
|            |    Approve cycle ruleset v3                                                         →   |
|            |    Review RCM row R-07 (changed)                                                    →   |
|            |                                                                                         |
|            |  Sources                                                                                |
|            |  ! Documents              84 · 12 unread                                            →   |
|            |  ✓ Data                   25 tables                                                 →   |
|            |                                                                                         |
|            |  Workpapers                                                                             |
|            |  ✓ Planning memorandum    Edited 12 Nov                                             →   |
|            |  ✓ Data analysis          2 memos · 24 analyses                                     →   |
|            |  Criteria                                                                               |
|            |    ! Main RCM             32 rows · 20 concluded                                    →   |
|            |                           ██████████████░░░░░░░░  14 effective · 4 exc · 2 no ctrl      |
|            |    ○ Registers                                                                      +   |
|            |  ◉ Testing                40/54 run · 6 exceptions                                  →   |
|            |  ⊘ Findings               6 · 3 confirmed · 3 draft                                 →   |
|            |  ○ Draft report                                                                     +   |
|            |    Working files          3 files                                                   →   |
|            |                                                                                         |
|            |  ─ Assistant · Engagement questions ▾ · + New chat ─────────────────────────────────────|
|            |                                                                                         |
|            |    Suggested:  [Run the 14 untested tests]  [Why is R-07 failing?]                      |
|            |  ┌────────────────────────────────────────────────────────────────────────────────────┐ |
|            |  │ Ask about the engagement, or tell the agent what to do…                            │ |
|            |  │                                                                                    │ |
|            |  │ @ Attach   Mode: Ask first ▾   Looking at: whole engagement          [[Send]]      │ |
|            |  └────────────────────────────────────────────────────────────────────────────────────┘ |
+------------+-----------------------------------------------------------------------------------------+
```

### 5.2 During an Active Conversation or Run in Flight

Once the user sends a message, clicks into the transcript, or arrives while a run is live/waiting, the status collapses to one strip. *Show status ▾* expands it again at any time. The run card in the transcript holds progress and inline approvals; the strip only says `Running 6/14`.

```text
+------------------------------------------------------------------------------------------------------+
| [✓] Treasury FY25 / Overview                                                         [+ New v]  [⋮]  |
+------------+-----------------------------------------------------------------------------------------+
|  (rail)    |  ◉ Testing next · 4 need a person · Running 6/14                       Show status ▾    |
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

### 5.3 Only Sources So Far (and Post-Sources Fork)

State icons carry readiness without wordy explanations (`◉` on unread documents, `✓` on imported tables, `⊘` on waiting items, `○` + inline `+` on unstarted items). Once documents are read and no workpaper exists yet, **nothing** is forced to `next`—the composer suggestions offer the branching choices instead.

```text
|  Sources                                                                                |
|  ◉ Documents              84 · 0 read                                               →   |
|  ✓ Data                   25 tables                                                 →   |
|                                                                                         |
|  Workpapers                                                                             |
|  ○ Planning memorandum                                                              +   |
|  ○ Data analysis                                                                    +   |
|  Criteria                                                                               |
|    ○ Risk & control matrix                                                          +   |
|    ○ Requirement registers                                                          +   |
|  ⊘ Testing                                                                              |
|  ⊘ Findings                                                                             |
|  ⊘ Draft report                                                                         |
|    Working files                                                                    +   |
|                                                                                         |
|  ─ Assistant · New chat ────────────────────────────────────────────────────────────────|
|                                                                                         |
|    Suggested:  [Read the 84 documents]  [Run data analysis]  [What did we receive?]     |
|  ┌────────────────────────────────────────────────────────────────────────────────────┐ |
|  │ Ask about the engagement, or tell the agent what to do…                            │ |
|  │                                                                                    │ |
|  │ @ Attach   Mode: Ask first ▾   Looking at: whole engagement          [[Send]]      │ |
|  └────────────────────────────────────────────────────────────────────────────────────┘ |
```

### 5.4 The Assistant on Overview

- **One chat, two placements.** On Overview the chat is docked at the bottom of the page; on every other page it is the right-side `AssistantPanel` drawer, so a question can still be asked about the row or document in front of the auditor. Both placements show the same chat and the same state (`useAssistantChat.ts`), and never at once: on Overview the header's `Assistant` toggle is hidden, and navigating to Overview with the drawer open closes the drawer and continues the conversation docked.
- **Expanded on arrival; collapses when you chat.** Opening an engagement or navigating to Overview always shows the full status first (5.1), even when the last chat has historical messages—except when a run is currently active or waiting on approval, where it opens straight into the collapsed strip + live run card (5.2). Sending a message or expanding the transcript collapses the status to the one-line strip; *Show status ▾* expands it again over the transcript.
- **A run lives in the conversation.** Its progress, approval batches, and questions live in the transcript's run card; the strip only names it. There is no separate run band, so run progress is drawn in one place.
- **The next step is a suggestion.** Suggestions above the composer follow the engagement's state: the `next` item leads when unambiguous; at an open fork (sources ready, no workpapers chosen yet), suggestions present the branching options (`Draft planning memorandum`, `Start a gap assessment`, `Build a checklist`, `Run data analysis`). Clicking a suggestion sends it as a message so the agent plans the run and asks where needed.
- **One filled button.** Before a conversation that is *Send*; while a run waits on the auditor it is the pending approval in the run card.
- **Chats.** The divider over the transcript picks between the engagement's chats (`Engagement questions ▾ · + New chat`), the same switcher the drawer holds today.
- **Grounding.** The composer says what it is looking at: on Overview the whole engagement, in the drawer the item open on screen (e.g., `R-07`).

### 5.5 How the Status Is Composed

- **`Needs a person` leads:** Top 3–4 items of `sign_off.queue`, changed records first, with `Review all →` on the header line. When empty, collapses to a single muted line (`✓ Nothing awaits a person`) or hides cleanly.
- **Exact rail order (`Sources` → `Workpapers`):**
  - `Sources` lists `Documents` and `Data` directly. State icons (`✓` / `◉` / `!`) replace wordy phrasing like *"not profiled"* (tables are profiled on import; `Data analysis` under `Workpapers` tracks saved analyses and EDA memos).
  - `Workpapers` lists each heading in rail order, with `Criteria` grouping each RCM and Requirement Register directly underneath. Criteria rows carry a compact progress bar (`14 effective · 4 exc · 2 no ctrl`, or `30 covered · 10 partly · 8 gap`).
  - Empty headings render muted with an inline `+` (or `⊘` when waiting on a prerequisite, with no extra explanatory sentence on the row).
  - `Working files` carries no state icon: it is never a stage.
- **At most one state is `next`:** Assign `◉` only when the files present imply an unambiguous step (unread documents → `Documents`; untested criteria → `Testing`; unconfirmed exceptions → `Findings`; confirmed findings with no report → `Draft report`). Never guess RCM/APM at a post-sources fork.
- **No staleness pane on Overview:** Currency (`artifact_currency`) stays in the backend and surfaces locally on affected workpaper pages (e.g., a subtle banner on Main RCM or Draft Report with *Preview* / *Make current* when relevant).
- **Run history:** Lives in the transcript's run cards and *All runs →* in the status header, replacing the old record footer.

### 5.6 What It Needs

- **Already there:** the review queue (`GET /sign-off/queue`), matrix roll-up and criteria results (`criteria.py`), test and finding counts, run history (`engagement_record`), durable chats with run cards, `@` artifact mentions, and UI context grounding (`assistant_chats.py`, `useAssistantChat.ts`, `ChatComposer.vue`), plus `engagement_files.currency()` for projected files.
- **Missing:**
  - **One state and summary per rail heading, derived from the files present.** Replaces the fixed controls-audit `_SPINE` in `engagement_record.py`. The home card (`WorkspaceProgress.vue`) should read the same derivation so the two never state different progress.
  - **A wide transcript layout.** The transcript, run cards, and approval batches are currently styled for a narrow drawer; docked on Overview, they need a readable full-width layout.
  - **Local staleness & `Make current` (deferred to workpaper views).** `engagement_files.currency()` already computes staleness for projected files, but currently returns `stale_members` refs without moved-parent labels and only inspects `members` (not native files). Extending it when adding local banners on RCM / Report views avoids blocking Overview.

---

## 6. Complete Surface Consolidation Map

| Current Surface / Hidden Control | Proposed Home | Notes |
|---|---|---|
| `EngagementRecordTab.vue` (`List` / `Board` / `Phases` / `Overview`) | **Overview** (single adaptive view) | Eliminates 3 redundant layout components (`RecordBoardView`, `RecordPhasesView`, `RecordOverviewView`). |
| `SectionSwitcher.vue` (16-item header dropdown) | **Binder Rail** (collapsible left sidebar) | Removes hidden navigation; rail toggle handles narrow viewports. |
| `FilesView.vue` and `DocumentsTab.vue` | Shared **Files** browser | The Source documents filter retains the review tools. Working files retains folder management. |
| `CycleTab.vue` (top-level page) | Sub-tab inside **RCM** (`Matrix` \| `Cycle & Rulesets` \| `Working Papers`) | Aligns with `artifact_kinds.py` (`cycle_ruleset` is a member of `rcm`). |
| `RegistersTab.vue` + `"Gap assessment"` button in `DocumentsTab.vue` | Individual registers under **Criteria** + `+ New → Checklist / Gap assessment` | Keep a contextual *"Assess regulation"* / *"Create checklist"* action on `regulation` documents in `DocumentsTab.vue`, routing directly to the created register. |
| `DataTab.vue` + `QueryTab.vue` | Unified **Sources → Data** workspace (`Tables & Profile` \| `Query` \| `Validation`) | Keeps both mounted in one host; removes a standalone top-level route. |
| `AnalysisTab.vue` (bench section beside the auditee's tables) | **Workpapers → Data analysis** | Saved analyses and EDA memos are the auditor's work, not the auditee's material. |
| `DataTestsTab.vue` + `DocTestsTab.vue` | Unified **Testing** workspace (`Data tests` \| `Document tests`) | Shared status/coverage header; ready for non-RCM criteria testing (`roadmap.md` §1.2). |
| `ChainView.vue` (stray link on Record bar & Switcher) | Contextual **Traceability lens** (drawer or sub-view) | Opened from an RCM row, a Finding, or a Report citation (`roadmap.md` §3 Evidence trace view). |
| `SkillPanel.vue` (buried under `Files/Skills`) | **Skills** under Toolkit + `+ New → Run skill` | First-class access across all engagement types. |
| `CriteriaSources.vue` (buried in Registers) | **Engagement Setup → Scope & Criteria** | Also surfaced as a quick link from Report when criteria are undeclared. |
| `Methodology knowledge` (buried in Documents overflow) | **Engagement Setup → Knowledge Packs** | Engagement-wide visibility rather than hidden inside Documents. |
| 3 Template dialogs (`ApmView`, `FindingsTab`, `ReportView`) | **Engagement Setup → Templates** (all 8 `TEMPLATE_NAMES`) | Retain lightweight *"Edit template"* deep links on each authoring page. |
| `AssistantPanel.vue` (right drawer on every page) | **Docked in Overview** under the status; the drawer everywhere else | One chat in either place, never both at once (Section 5.4). |
| `NewEngagementDialog.vue` (`"Here's what I'd do"` 20-step RCM preview) | **Simplified creation dialog** (name, optional brief, agent mode) | Removes the hardcoded RCM plan preview so creation matches Principle 4. |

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
  - `files` → `/workspace/:id/files` with optional `scope=working` and `file=<id>`
  - `documents` → `/workspace/:id/files?scope=sources` with optional `doc` and `page`. Old `/bench/documents` bookmarks redirect here.
- **New destination keys:**
  - `skills` → `/workspace/:id/skills/:name?`
  - `setup` → `/workspace/:id/setup` (`?tab=scope|templates|knowledge`)
- **Single host simplification:** `AuditFileView.vue` and `WorkbenchView.vue` can eventually collapse into one workspace content host inside `WorkspaceView.vue`, since the binder rail replaces the old `file` vs. `bench` surface split.

---

## 8. Phased Rollout Plan

Each phase ships independently without a big-bang rewrite.

### Running Both Shells in Parallel

The new shell is built beside the old one, not in place of it, because it will not be fully functional at once. The redesign changes the *shell* (header, rail, landing page); the pages inside it are shared, so both shells host the same page components.

- **One app, two shells, one toggle.** A per-browser setting (`aw.shell`: `classic` | `binder`) chooses the shell, switched from the `⋮` menu (*Try the new layout* / *Back to the classic layout*). It defaults to `classic`, so nothing changes for anyone who has not opted in.
- **Same URLs in both.** `WorkspaceView` draws the rail only in `binder` mode; `AppHeader` keeps `SectionSwitcher` only in `classic`. A deep link or a backend navigation target (`target: { tab, query }`) opens the same page in either shell. The one route that differs is the landing page: `/workspace/:id` is the engagement record in `classic` and Overview in `binder` (once Overview exists).
- **New surfaces are additive.** New routes (`skills`, `setup`) exist in both modes but are linked only from the binder shell. Consolidated workspaces (Testing, Data, the matrix with its Cycle tab) are new *host* components wrapping the existing tabs, which stay untouched for `classic`; in `binder` mode `useWorkspaceNavigation` resolves the affected destination keys (`cycle`, `query`, `data-tests`, `doc-tests`) to the new hosts.
- **Shared pages are not edited until cutover.** Changes that would alter a page both shells use (moving template dialogs out, removing the Documents gap-assessment button, retiring `CriteriaSources` from Registers) wait for Phase 4 or sit behind the same flag.
- **Not a branch, not a `/v2/` prefix.** A long-lived branch drifts from a fast-moving `main`; a URL prefix would drop users back into the old shell from every link inside a shared page or from the backend.

### Phase 1 — Binder Rail, Direct File Viewing & Creation Cleanup

Done. All of Phase 1–3 ships behind `aw.shell = binder`; the classic shell is untouched until Phase 4.
- **The rail** (`components/shell/BinderRail.vue`, model in `binderRail.ts`) in `WorkspaceView.vue`, collapsible to icons, fed by `GET /files/tree` and `GET /sign-off/queue` through one per-workspace store (`composables/useBinderFiles.ts`) that the rail, the start page and `+ New` share. It refetches whenever the shell reloads the workspace or its phase status. The tree marks the memorandum `empty` until text is written. Criteria sources are not read yet: the rail lists every matrix and register, and the declaration stays on the registers page until Engagement Setup (Phase 3).
- **Empty headings** are one muted row with a `+`. The row opens `/start?heading=<id>` (`BinderStart.vue`, a binder-only section): what the workpaper is, what it is made from, and the ways to add one, the usual one filled. Once the heading holds something the page hands over to it.
- **One table of additions** (`binderCreate.ts`) feeds the rail's `+` (a menu, or the one choice run directly), the start page and the header's **`+ New`** (`BinderNewMenu.vue`: Import, New checklist, Checklist from a document, Gap assessment, New matrix, New data/document test, New Markdown file, Run <skill>). `useBinderCreate.ts` carries a choice out the same way from all three:
  - *Draft with the agent* sends the request the engagement record's row sends (prompt and `requested_outcomes`); a test holds every outcome to a capability the backend declares.
  - The registers' document-led dialogs (`ChecklistDialog`, `AssessDialog`) are reused as they are; a hand-made checklist, a Markdown file and a folder are small forms in `BinderCreateHost.vue` posting what their pages post; workbook and file uploads open the picker in the click that asked.
  - What a page already makes opens there with a `create` key: `apm?create=1` (the editor), `coverage?create=matrix` (the matrix page's own dialog), `data-tests` / `doc-tests` `?create=1`.
- **Files and workpapers open alone.** A named file (`/files?file=<id>`), register (`?register=`), matrix (`?matrix=`, new) or memo (`?memo=`, new) opens without the page's own list or switcher, since the rail lists them. With nothing named, the page is whole (the Files page's folder actions, the registers page's create buttons).
- **Interim rail children** until Phase 3: each matrix expands to *Matrix · Cycle · Chain*, `Data` to *Tables · Query*, Testing to *Data tests · Document tests*.
- **Tests hold the rail complete**: every `WorkspaceDestination` (except `rcm-row`, `console`, and the `documents` scoped alias into `files`) is reachable from a rail row or a `+` choice, and every file kind `artifact_kinds.FILE_MODES` declares maps to one heading or is listed as deliberately unplaced.
- **`NewEngagementDialog.vue`** in binder mode drops the controls-audit plan, the step count and the estimate, keeping where the agent's requests go.
- **Narrow-screen rail overlay & binder breadcrumbs**: below `64rem`, the rail moves to a slide-over overlay opened from the header toggle (`AppHeader.vue`), closing on backdrop click, `Escape`, or navigation without changing the desktop collapsed preference. `AppHeader.vue` displays the rail's hierarchical path (`Workpapers > Criteria > ISO 27001 gap`), falling back to page crumbs for deep sub-pages (`RcmRowView`, `BinderStart`).

### Phase 2 — Overview & Docked Assistant

Done. All behind `aw.shell = binder`:
- **The status** (`backend/app/engagement_overview.py`, `GET /engagement/overview`, cached per workspace like the record): what needs a person (the first four queue items, changed records first), then each rail heading in order with a state, terse figures, and for each matrix and register a criteria bar. At most one `next`: unread documents, then untested criteria, then exceptions with no finding, then confirmed findings with no report. With sources in and no workpaper, `fork` is set and nothing is `next`. It reads the stages' readiness through the record's own store (`engagement_record.stage_readiness`), so it costs no second sweep.
- **The page** (`components/overview/`): `OverviewView.vue` is what `/workspace/:id` shows in binder mode; `OverviewStatus.vue` draws the summary grid, joined to the rail's destinations and `+` actions, with **Brief** (edit entity/period) and **All runs** (run history drawer + diagnostics link) in the status header; `overviewStatus.ts` is the pure model (bar words, suggestions, collapsed strip).
- **The docked chat**: `ConsoleThread` under the status, with the drawer's chat switcher and a `"Looking at: whole engagement"` scope indicator in the composer. On Overview the header's Assistant toggle and the drawer are not drawn, and arriving with the drawer open closes it. The status collapses to one strip when a message is sent or a run is live; *Show overview* opens it again. Suggestions sit above the composer (a new `above-composer` slot) and are sent as messages, so the agent plans the run and asks where it must.
- **The wide thread**: the transcript is a size container (`thread`), and at 44rem or more every card in it — briefings, context reads, run cards, approvals, questions — spans one reading column, the agent's prose is at reading size, and the drawer's smaller type steps up. Approvals lay their spec fields out side by side and give diffs room. The narrow drawer is untouched; the expanded drawer gets the wide layout too. On Overview the status, the chat's head, the transcript, the suggestions and the composer share one column (`--aw-thread-width`, 56rem).
- **Home card alignment (`WorkspaceProgress.vue`)**: `engagement_overview.card_progress()` derives a 4-segment file-driven summary (`Sources`, adaptive `Criteria`/`Analysis`/`Planning`, `Testing`/`Findings`, `Report`) from the cached overview projection, served as `overview_progress` in workspace listings and rendered by `WorkspaceProgress.vue` so Home cards and Overview never disagree (while preserving the legacy `progress` field until Phase 4 cutover).
- Deferred to Phase 4 cutover: retiring `_SPINE` in `engagement_record.py` and deleting the four classic record layouts (`EngagementRecordTab`, `RecordBoardView`, `RecordPhasesView`, `RecordOverviewView`).

### Phase 3 — Surface Consolidation & Local Staleness
- **Done — Toolkit & Setup (`Skills` + `Engagement Setup`):**
  - Lifted `SkillPanel.vue` out of `FilesView.vue` into its own `/workspace/:id/skills` route (`components/skills/SkillsView.vue`) with search, creation, acceptance, run, and delete flows, linked from `Toolkit & setup → Skills`, `+ New → Run <skill>`, and the review queue; legacy `/files?scope=skills` links redirect cleanly to `/skills`.
  - Built `/workspace/:id/setup` (`components/setup/EngagementSetupView.vue`) under `Toolkit & setup → Engagement setup` with `Scope & criteria` (engagement brief + `CriteriaSources`), `Templates` (all 8 `TEMPLATE_NAMES`), and `Knowledge packs` (upload, search, inspect/edit, delete). Removed the buried `CriteriaSources` panel from `RegistersTab.vue`, removed the buried `Methodology knowledge` overflow drawer from `DocumentsTab.vue`, and replaced the 3 duplicate inline template drawers in `ApmView.vue`, `FindingsTab.vue`, and `ReportView.vue` with *"Edit template"* deep links to `setup?tab=templates&template=...`.
- **Remaining:**
  - Fold `CycleTab.vue` into RCM as per-matrix tabs (`Matrix` | `Cycle & Rulesets` | `Working Papers`).
  - Merge `QueryTab.vue` into `DataTab.vue` (`Sources → Data` workspace).
  - Combine `DataTestsTab.vue` and `DocTestsTab.vue` under one `Testing` workspace.
  - Convert `ChainView.vue` into a contextual traceability view launched from rows, findings, and report citations.
  - Surface local staleness banners and `"Make current"` (`/engagement/current`) directly on affected workpaper pages (e.g., Main RCM, Draft Report), extending `engagement_files.currency()` with moved-parent labels and native-file support as needed.

### Phase 4 — Cutover

Done (ahead of Phase 3 so surface consolidations build directly on the single binder shell without parallel-shell branching):
- **Retired the classic frontend shell:** deleted `SectionSwitcher.vue`, `EngagementRecordTab.vue` (+ test), and the `components/record/` layout views (`RecordBoardView`, `RecordPhasesView`, `RecordOverviewView`, `recordViewModel.ts`), removed the `aw.shell` layout toggle from `useShellLayout.ts` and `AppHeader.vue`, and removed classic-only branches from `EngagementRecordView`, `WorkspaceView`, `NewEngagementDialog`, `RcmMatrices`, `RegistersTab`, and `AnalysisSummary`.
- **Kept backend readiness machinery:** `backend/app/engagement_record.py` remains for `stage_readiness()` / `_report_markdown()` used by `engagement_overview.py`, `stage_status.py`, and `assistant_chats.py`; the `_SPINE` projection can be trimmed once no diagnostics or tests depend on it.
- **Kept the shared Files browser** (`FilesView.vue`) as the single unified `Files` rail entry.

---

## 9. Open Design Decisions

1. **Rail ergonomics with the Assistant open:** Default rail width (~240 px) with auto-collapse to an icon/overlay toggle below ~1280 px (or when both wide data grids and the Assistant sidecar are open simultaneously).
2. **Scaling many criteria and working files:** When an engagement has many matrices, registers, memos, or working files, cap expanded lists in the binder rail (e.g., show active/recent items + inline filter) so the rail stays scannable without losing direct access.
