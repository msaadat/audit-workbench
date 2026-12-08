# Risk assessment and annual audit plan: design

Status: draft for discussion, 8 December 2026. Storage decided (§10).

## 1. What this is

An audit function's yearly risk assessment of its **audit universe**. It
scores every auditable unit under a methodology, rates it, and decides from
the rating and the audit history which units are due. The result is the
annual plan put to the Audit Committee.

It sits above engagements: it decides which engagements happen. So it is a
**separate top-level feature**, reached from the home page beside the
engagement list, not a page inside an engagement.

Two rules shape the whole design:

1. **The methodology is data, not code.** Every firm scores differently:
   different factors, scales, weights, bands and cycles, sometimes a
   likelihood × impact matrix in place of a weighted sum. A firm states its
   methodology once, by typing it in or importing it. The app computes from
   what it states. A weighted-sum methodology is included as a worked
   example (§3.7), and nothing in the code is specific to it.
2. **A year is carried forward, not rebuilt.** Each year starts as a copy of
   the last. The auditor changes what moved, by hand or by telling the model
   what changed ("the branch network grew substantially"). The model
   proposes which units that affects and how; the auditor accepts or rejects
   each change. Every change records who made it and why, so "what changed
   since last year" can always be read back.

## 2. Concepts

| Concept | What it is |
|---|---|
| **Risk assessment workspace** | One audit function's universe, e.g. "Financial Management Risk Assessment" or "IT Audit Risk Assessment". Long-lived. Holds its methodology, its documents and one assessment per year. A workspace of its own kind, never confused with an audit workspace (§10). |
| **Methodology** | Factors, groups, scales, the score formula, the rating rule, override rules, and the coverage cycle. Versioned: each assessment records the version it was scored under. |
| **Assessment** | One year of the workspace, e.g. 2026. Holds the unit list as it stood that year, the scores, overrides, top-down drivers and the plan. Made by carrying the previous year forward, or from an import. |
| **Unit** | One auditable function, process or location: business group, name, description, materiality basis. |
| **Engagement** | The audit that covers one or more units. Finance Audit covers 7 units, FI Audit 3. Plan lines are engagements. |
| **Audit history** | The years each unit was audited, and the opinion given. Gives "last audit" and "years since". |
| **Top-down driver** | An external, regulatory or strategic risk factor, the assessment of it, and the units it affects. |
| **Plan** | The year's engagements: those due under the coverage rule, units scoped in by hand, and other engagements, linked to units or not (regulatory, special, ad hoc). §4.5. |

## 3. The methodology model

A methodology has six parts. Each is one sheet of the import template (§6)
and one section of the Methodology page.

### 3.1 Factor groups

The headings factors are added up under. A common two-group setup has
inherent risk and control risk.

| Field | Meaning |
|---|---|
| `id` | Short name the score formula uses, e.g. `IR`, `CR`. |
| `name` | "Inherent risk". |
| `aggregation` | How the group's factors combine: `sum`, `mean`, `max`, `weighted_sum` or `weighted_mean`. |

### 3.2 Factors

| Field | Meaning |
|---|---|
| `id` | e.g. `materiality`, `fraud`. |
| `group` | A group id. |
| `name` | "Materiality / Criticality". |
| `scale_min`, `scale_max` | e.g. 1 and 10. Every score is checked against these. |
| `weight` | Used only by `weighted_*` aggregation. |
| `guidance` | What a score means, optionally by level: "7–10 high: …, 4–6 medium: …, 1–3 low: …". The model is shown this, so it is how the model learns the firm's scoring standard. |

### 3.3 Score formula

One arithmetic expression over the group ids, e.g. `round(IR * 0.8 + CR * 0.2)`.
Only `+ - * /`, brackets, numbers, group ids and the functions `round`,
`min`, `max` and `abs` are allowed. `round` uses half-away-from-zero rounding
to match spreadsheet `ROUND(..., 0)` semantics. The expression is parsed and
checked when the methodology is saved; it is never evaluated as Python. A
methodology with no total score (a pure matrix method) leaves it empty.

### 3.4 Rating rule

The rating scale is an ordered list, highest first:

| Field | Meaning |
|---|---|
| `id` | `H`, `M`, `L` (or five levels, or any other set). |
| `label` | "High". |
| `colour` | For the heat list. |
| `cycle_years` | The coverage cycle (§3.6). |

The rating comes from one of two rule types:

- **Bands** (as in the worked example in §3.7): each rating has a lower bound
  on the score, so H ≥ 58, M ≥ 34, L below that. Bounds must fall as ratings
  fall.
- **Matrix**: two groups (e.g. likelihood and impact) are each banded, and a
  grid maps each pair of bands to a rating. This is the common alternative
  shape, and supporting it now keeps the model honest about "different
  methodologies".

### 3.5 Overrides

| Field | Meaning |
|---|---|
| `allowed` | Whether the final rating may differ from the computed one. |
| `justification_required` | Refuse an override with no reason. Default on. |
| `direction` | `any` or `up_only`. |

The computed rating is always kept beside the override, so overrides can be
counted and read: "8 of 14 High ratings are overrides".

### 3.6 Coverage

| Field | Meaning |
|---|---|
| `cycle_years` per rating | e.g. H 1, M 3, L 5. |
| `never_audited` | `due` (default) or `not_due`. |
| `engagement_rating` | How an engagement takes its rating from its units: `highest` (default). |
| `engagement_due` | `any_unit_due` (default) or `all_units_due`. |

A unit is **due** when `plan_year − last_audit_year ≥ cycle_years` for its
final rating (or when never audited and `never_audited` is `due`). The
coverage status is then:

- `planned`: due and selected (or scoped in by hand);
- `covered_last_year`: not planned this year, and audited in `plan_year − 1`;
- `subsequent`: not planned this year and not audited in `plan_year − 1`.

The coverage rule proposes; the auditor decides. Any unit can be scoped in
although it is not due, and a due unit can be deferred. Each needs a reason,
the same way an override does (§4.5).

A firm often compares alternative cycle policies before settling the plan —
for example, a 1/2/3-year cycle versus a 1/3/5-year cycle for H/M/L. Here
these become **named coverage scenarios**: the same ratings evaluated under
different cycles, one marked active, with the resulting plan's size shown
under each. That is phase 2, not phase 1.

### 3.7 Worked example: weighted-sum methodology

```yaml
groups:
  - {id: IR, name: Inherent risk, aggregation: sum}
  - {id: CR, name: Control risk,  aggregation: sum}
factors:      # every factor on a 1–10 scale
  IR: [materiality, change_people, strategic_governance, financial,
       operational, technology_is, regulatory, financial_reporting,
       fraud, conduct_reputational_legal]
  CR: [control_environment, prior_ia_results]
score: round(IR * 0.8 + CR * 0.2)
rating: {rule: bands, scale: [{H: 58}, {M: 34}, {L: 0}]}
override: {allowed: true, justification_required: true, direction: any}
coverage: {H: 1, M: 3, L: 5, never_audited: due}
opinions: [Satisfactory, Fair, Marginal, Unsatisfactory]
plan_line_types: [Risk-based, Regulatory, Special, Ad hoc, Management request]
```

The Methodology page shows each group's **effective weight** beside its
stated one. Here inherent risk can contribute up to 80 points (10 factors ×
10 × 0.8) and control risk up to 4 (2 factors × 10 × 0.2). This changes
nothing about the method; it is a fact the reviewer of the method should see.

For `plan_year = 2026` under the 1/3/5 cycle above, four illustrative units
compute as follows:

| Unit | IR | CR | Score | Computed | Override | Final | Last audit | Years since | Due | Coverage |
|---|---|---|---|---|---|---|---|---|---|---|
| Unit A | 31 | 9 | 27 | L | — | L | 2025 | 1 | No | `covered_last_year` |
| Unit B | 55 | 10 | 46 | M | — | M | 2023 | 3 | Yes | `planned` |
| Unit C | 62 | 12 | 52 | M | H | H | 2025 | 1 | Yes | `planned` |
| Unit D | 40 | 8 | 34 | M | — | M | 2024 | 2 | No | `subsequent` |

### 3.8 Versions

Saving a changed methodology makes a new version. An assessment records the
version it is scored under. Moving an assessment to a new version recomputes
every rating and shows the auditor what moved before it is saved. A
methodology is never changed under an assessment silently.

## 4. The assessment data

### 4.1 Units

`id`, `business group`, `name`, `engagement`, `description`,
`materiality basis` (free text: staff strength, volumes, amounts), and
`in scope` (yes or no). Units are keyed by `id`, so renaming a unit or moving
it to another group or engagement keeps its history.

### 4.2 Scores and overrides

For each unit:

- one score per factor;
- a **rationale**: the unit's "Comments" column, saying why it scores as it
  does;
- an optional note per factor;
- an optional override, with its justification.

Group totals, the score, the computed rating, the final rating, last audit,
years since and due are **computed, never stored as authority**. They are
recomputed in Polars from the scores, the history and the methodology. So
the stale copies and broken `#N/A` lookups common in spreadsheet workbooks
cannot happen: there is one source, and every view and export reads it.

### 4.3 Audit history

One entry per unit per year audited: the year, the opinion (on the
methodology's opinion scale: Satisfactory, Fair, Marginal…) and optionally
the engagement it came from. A later version can fill this in from completed
engagement workspaces (§9).

### 4.4 Top-down drivers

| Field | Meaning |
|---|---|
| `area` | External environment, Regulatory environment, Bank strategy… |
| `risk factors` | What is happening. |
| `assessment` | Internal audit's response to it. |
| `indicators` | Optional small table, e.g. branches 1,482 → 1,818. |
| `impacted units` | Each with the impact on it, in words. |
| `sources` | Documents in the workspace the driver rests on (strategy papers, State Bank circulars). |

A driver links to the unit changes it caused (§5), so the paper can say
"branch expansion raised Engineering & Projects and Procurement to High".

### 4.5 Plan lines

The plan is a list of lines, and a line comes from one of three places:

| Origin | What it is | Example |
|---|---|---|
| **Due** | Made by the coverage rule (§3.6) for an engagement whose units are due. | Finance Audit (Regulatory Reporting is High). |
| **Scoped in** | A unit put in the plan by hand although it is not due. Needs a reason. | Quality Assurance, at management's request. |
| **Other** | An engagement the coverage rule does not make: regulatory reviews, certifications, special assignments, ad hoc requests. It may cover one or more units, or none. | Outsourcing (regulatory); Single Depositor View; SDRP semi-annual; an unplanned investigation. |

Every line has: a title, a **type** (risk-based, regulatory, special, ad
hoc, management request; the list is part of the methodology, so a firm
names its own), the units it covers (none for an engagement outside the
universe), a reason, a frequency (below), the number of entities for a one-off line
not tied to units, and notes. A line covering units shows their highest
rating; a line covering none has no rating.

**Frequency.** A line is either one-off (the default) or **frequency
based**: monthly, quarterly, semi-annual, or a number of occurrences the
firm states. A frequency-based line makes one **occurrence** per period,
each labelled with its period ("Home Remittance Claims – Jan 2026", "A-Series
Review – Q2 2026"), and optionally a due date, stated as days after the
period ends (e.g. 30). The entity or occurrence count for such a line (e.g.
12 for monthly, 4 for quarterly, 2 for semi-annual) is then the count of its
occurrences, not a number typed in. Frequency is independent of origin and
type: it is usually a regulatory line, but any line can repeat.

Each occurrence has its own status and its own audit (§4.7). Cancelling one
occurrence (a month with no claims, say) needs a reason and leaves the rest
of the line as it is.

A **deferral** is the opposite act: a due line taken out of the year, with a
reason. It stays visible on the dashboard as deferred, so the committee sees
what the rule asked for and what was decided.

**Changes after approval.** Locking a year (§7) freezes its scores and
ratings, not its plan. Ad hoc and regulatory work arrives during the year,
so lines can still be added, deferred or cancelled after the plan is
approved. Each such change is recorded as a **plan amendment**: who, when
and why. The dashboard shows the plan as approved beside the plan as it now
stands.

### 4.6 Change log

Every change to a score, rationale, override, unit or driver is recorded
with: what changed, from what, to what, who made it (a person, or a model
run and its instruction), when, and why. The assessment's "changes since
last year" view and the paper's top-down section both read this log.

### 4.7 Engagements started from the plan

The plan is where the year's audits start. Every plan line, whatever its
origin, has **Start engagement**, which creates an audit workspace for it
("Finance Audit 2026" by default; the name can be changed) and links the two
both ways:

- the plan line records the audit workspace it started;
- the audit workspace records where it came from (risk assessment workspace,
  year, engagement). This is the one link allowed between the two kinds.

A plan line can also be linked to an audit workspace that already exists.

For a frequency-based line, each **occurrence** is started and linked on its
own ("Home Remittance Claims – Mar 2026"), because each is its own piece of
work with its own data, results and report. Starting an occurrence offers to
**copy the previous occurrence's set-up** into the new workspace: its
memorandum, matrix, tests and templates, without its data, results or
findings. The same review then runs on the new period's data. (Copying a
set-up between audit workspaces is new; until it exists, each occurrence
starts empty.)

**What the new audit receives.** A read-only *risk assessment extract*,
filed in the audit workspace: the units the engagement covers, each with its
description, materiality basis, factor scores, rationale, final rating and
any override justification; the top-down drivers that affect those units;
and each unit's last audit and opinion. Planning reads it through a declared
context source, so the memorandum starts from why the engagement is in the
plan. The extract is a snapshot taken at the start. If the assessment later
changes for those units, the audit shows that the extract is out of date and
offers to refresh it; it never changes by itself.

**Status, read from the audit.** A plan line's status is derived from its
linked audit workspace, never typed. The engagement's own phase states
(`engagement_progress`) give:

| Status | When |
|---|---|
| Not started | No audit workspace is linked. |
| Planning | Linked; planning not complete. |
| Fieldwork | Planning complete; fieldwork not complete. |
| Reporting | Fieldwork complete; the audit not yet verified complete. |
| Completed | The audit is verified complete (`audit.verified`) and its report states an engagement rating. |

A frequency-based line's status summarises its occurrences: "5 of 12
completed, 1 overdue". An occurrence is overdue when its due date has passed
and it is not completed.

Three statuses are set by a person, each with a reason: **Deferred** (moved
to a later year), **Cancelled**, and **Completed outside the app** (with the
opinion, for audits not run in this tool). A linked audit workspace that is
deleted returns its line to Not started, with a note saying so.

**Completion feeds the history.** A completed engagement's report rating
(Satisfactory, Fair, Marginal, Unsatisfactory) becomes an audit-history
entry for each unit it covered, for that year, recorded in the change log as
coming from that engagement. So next year's "last audit" and the
prior-results factor can be read rather than typed.

Reading a linked audit's status needs access to it. Where the person
viewing the plan cannot open the linked audit, the line says so instead of
guessing its status.

## 5. The model

### 5.1 Carry forward

"Start 2027 from 2026" copies the units, scores, rationales, overrides,
drivers and recurring *other* plan lines (a quarterly or regulatory review; a one-off ad hoc line is not carried), and marks each one *carried forward*. It
takes the audit history from the year's engagements: a completed linked
engagement has already written its entry (§4.7). For lines completed outside
the app, or never started, it asks once: completed, and with what opinion,
or carried into the new year? This step is deterministic: no model turn.

### 5.2 Instructions

The assessment page has one free-form box: *what changed this year?* For
example:

> Branch network increased by about 20% (1,482 to 1,818). Headcount up from
> 19.8k to 23.8k.

One model turn reads:

- the methodology, including each factor's guidance;
- every in-scope unit, compactly: name, group, engagement, description,
  materiality basis, current scores, rationale, last audit and opinion;
- the current drivers;
- any documents the auditor attaches to the instruction.

It returns one proposal:

- **drivers**: a new or revised top-down driver, worded as the instruction
  supports;
- **unit changes**, per affected unit: the factor changes (factor, from, to,
  reason), a revised rationale, and the driver each change comes from;
- **not affected**: left implicit. A unit the proposal does not name is
  unchanged.

Before the auditor sees anything, code checks the proposal. Every factor
must exist; every value must be within its scale; every `from` must match
the current score (a stale proposal is refused rather than applied over a
newer edit); and every change must carry a reason.

The auditor then reviews it on one screen. Each unit shows its changes, and
its score and rating **before → after**, and whether its coverage status
moves (e.g. "becomes due in 2026"). Each change can be accepted or rejected;
accepted changes are committed together.

The same mechanism answers narrower instructions: "rescore Basel Unit; key
staff have left", "score these five new units from their descriptions", or
"draft rationales where they are blank".

### 5.3 Where it runs

Through the existing machinery, not a new path. A registered worker
(`risk.revision`) and executor go through the unit pipeline, with a declared
context preset (`risk.universe`), budgets, the proposal sidecar and
approvals. A crash after the proposal is written does not bill again.

The universe rows are the auditor's own judgments (scores and rationales),
not engagement table data. They are the subject of the question, so they
are supplied whole, the way RCM rows are, under their own permission
(`allow_universe_records`). A universe larger than the context budget is
narrowed by lexical relevance to the instruction, and the proposal states
which units it did not see.

## 6. The import template

One `.xlsx`. Every sheet is optional, so a firm can import only its
methodology, only its data, or both. Export writes the same template, with
the computed columns added (and ignored on import). Next year's file can
therefore be edited in Excel and imported back.

| Sheet | One row per | Columns |
|---|---|---|
| `Methodology` | setting | `Setting`, `Value`. Settings: `name`, `score_formula`, `rating_rule` (bands or matrix), `override_allowed`, `override_justification_required`, `override_direction`, `never_audited`, `engagement_rating`, `engagement_due`. |
| `Ratings` | rating, highest first | `Rating ID`, `Label`, `Min score` (bands only), `Cycle years`, `Colour`. |
| `Rating matrix` | matrix cell (matrix rule only) | `Row band`, `Column band`, `Rating`. |
| `Factor groups` | group | `Group ID`, `Name`, `Aggregation`. |
| `Factors` | factor | `Factor ID`, `Group ID`, `Name`, `Scale min`, `Scale max`, `Weight`, `Guidance`. |
| `Opinions` | audit opinion, best first | `Opinion`. |
| `Assessment` | the year | `Setting`, `Value`: `year`, `as_of`. |
| `Units` | unit | `Unit ID`, `Business group`, `Unit`, `Engagement`, `Description`, `Materiality basis`, `In scope`, then **one column per factor, headed by its Factor ID**, then `Rationale`, `Override`, `Override justification`. |
| `Audit history` | unit and year audited | `Unit ID`, `Year`, `Opinion`, `Engagement`. |
| `Top-down` | driver and impacted unit | `Driver ID`, `Area`, `Risk factors`, `Assessment`, `Unit ID`, `Impact`. A driver's own columns repeat on each of its rows. |
| `Plan lines` | line added or deferred by hand | `Action` (Add or Defer), `Engagement`, `Type`, `Unit IDs` (semicolon-separated; empty for an engagement outside the universe), `Reason`, `Frequency` (one-off, monthly, quarterly, semi-annual, or a number), `Due days after period` (optional), `Entities` (one-off lines only), `Recurring` (carried into next year: yes or no), `Notes`. Lines due under the coverage rule are computed, not imported. |
| `Plan line types` | type | `Type`. Part of the methodology. |

The `Units` sheet is wide (one column per factor) because most existing
spreadsheet risk assessments are laid out that way. Migrating an existing
spreadsheet is then mostly pasting columns under their `Factor ID` headers
and unpivoting year-by-year audit flags into `Audit history` rows.

The import is **checked, shown, then committed**, never half-applied:

1. Everything is checked before anything is written. Problems are listed by
   sheet, row and column: an unknown factor id, a score outside its scale,
   an override with no justification, a unit id used twice, a history row
   for an unknown unit, a formula naming an unknown group.
2. A preview shows what will be created or changed, including ratings
   before → after where an assessment already exists.
3. Committing applies it in one transaction and records it in the change
   log as an import.

## 7. Pages

The home page has two lists, **Audits** and **Risk assessments**. A risk
assessment workspace opens on its own shell; none of the engagement pages
exist there.

**There is one workspace per audit function, not one per year.** "Financial
Management Risk Assessment" holds 2026, 2027 and every later year. The shell's
header has a
**year switcher**: it lists the years held, opens on the latest, and offers
**New year**, which carries the latest year forward (§5.1) or starts the
year from an import. A year once approved by the Audit Committee can be
**locked**: it stays readable, and it stays the basis the next year was
carried from, but its scores and ratings can no longer be edited. Its plan
still takes amendments (§4.5). Unlocking is a recorded act.
The methodology belongs to the workspace, and each year names the version
it is scored under (§3.8), so a method changed in 2027 leaves 2026's ratings
as they were approved.

Inside the workspace:

- **Methodology**: the six parts of §3, editable, with validation as you
  type, effective weights, and a worked example row ("a unit scoring … rates
  M").
- **Assessment** (the year the switcher shows):
  - **Grid**: units grouped by business group; factor scores editable in
    place; computed totals, score, rating, override and final rating;
    filters by rating, coverage and "changed since last year"; changed cells
    marked; a cell's history on hover.
  - **Top-down**: the drivers and their impacted units.
  - **Plan dashboard**: the year's whole audit plan in one view.
    - Headline counts: engagements planned, and how many are not started,
      in planning, in fieldwork, reporting, completed, deferred or
      cancelled; the same split by risk rating, so High-risk coverage can be
      read on its own, and by origin and type (due, scoped in, regulatory,
      ad hoc…), so the share of the year spent outside the risk-based plan
      is visible.
    - The plan as approved beside the plan as it stands, with every
      amendment since approval (added, deferred, cancelled) and its reason.
    - **Add to plan**: scope in a unit, or add another engagement (with or
      without units); **Defer** on a due line.
    - One row per plan line: engagement, rating, units covered, last audit,
      status, the linked audit (one click opens it), and Start engagement
      where there is none. A frequency-based line opens into its
      occurrences: a strip of periods (Jan … Dec) coloured by status, with
      overdue ones marked. Rows can be filtered by status, rating and
      business group.
    - Coverage: units by coverage status (e.g. 29 planned / 14 covered last
      year / 30 subsequent), and the heat list by business group.
    - Completed engagements' ratings beside the rating each unit was given,
      so a High-risk unit that came back Satisfactory, or a Low that came
      back Unsatisfactory, stands out for next year.
    - Under the "Risk assessments" list on the home page, each workspace's
      card shows the latest year's plan progress (e.g. 7 of 29 completed).
  - **Changes**: the change log, filterable by source (import, carried
    forward, person, model).
  - The instruction box (§5.2), and its proposal review.
- **Import / Export** on the workspace and on each assessment.

## 8. Phases

In the order agreed:

1. **The mechanics.** The `risk_assessment` workspace kind, its home list,
   its shell and the kind checks (§10). The methodology model, its validation, versions, the
   expression checker, the Methodology page, and import and export of the
   methodology sheets. Rating and coverage computation, verified against a
   self-contained test fixture covering the weighted-sum worked example
   (§3.7), a matrix methodology, overrides, never-audited units, and boundary
   scores: every score, rating, due flag and coverage status must match.
2. **The data.** Assessments; units, scores, overrides and
   history; the grid; the plan view and its lines (due, scoped in, other,
   deferrals, amendments after approval); the full import and export; carry
   forward; the change log; coverage scenarios.
3. **The model.** Top-down drivers, the instruction box, the `risk.revision`
   worker and executor, and the proposal review.
4. **The output.** The Audit Committee paper as a document on the sheet with
   Word export: approach (written from the methodology), the universe heat
   list, top-down drivers, the bottom-up grid, the plan. Excel export of the
   grid in the firm's own layout.
5. **Engagements and the plan dashboard.** Start engagement and linking, the
   risk assessment extract, derived statuses, the person-set statuses,
   completion writing the audit history, and the dashboard (§4.7, §7). It
   needs only phase 2, so it can move ahead of phases 3 and 4 if you want
   the dashboard sooner.

## 9. Later, not v1

- Resourcing: days, team, hours by role and grade, capacity against need.
- Copying one audit workspace's set-up into another, for frequency-based
  occurrences (§4.7).
- The execution schedule: assignments, timeline and status.
- Mapping the organisation chart (e.g. an HR org-unit roster) to the
  universe, to find units nobody covers.
- The annual "health check" of Medium and Low units not selected.
- Sharing a risk assessment workspace across a team. Workspaces are single-owner today; the
  `workspace_members` table exists, but nothing writes it.

## 10. Storage: decided

**Each universe is a workspace of its own kind**, titled for its audit
function: "Financial Management Risk Assessment", "IT Audit Risk Assessment".
It reuses the
resolver, revisions, runs, budgets, telemetry, documents (the top-down
sources) and the assistant drawer as they are. A separate store was
rejected: it would need its own run store, telemetry, document handling and
access checks.

Audit workspaces and risk assessment workspaces are kept apart everywhere:

- **Kind.** A workspace has a `kind`: `audit` or `risk_assessment`, chosen
  at creation and never changed. It is stored in the manifest (the
  authority) and copied to the registry's `workspaces` row through a
  control-plane migration, so the home page can list by kind without opening
  every workspace. A workspace with no kind is `audit`, so every existing
  workspace stays what it is with no rewrite.
- **Home page.** Two lists, **Audits** and **Risk assessments**, each with
  its own create button. A risk assessment card shows its latest year and
  its H/M/L counts, not the four engagement phases.
- **Routes.** A risk assessment workspace has its own shell and URL
  (`/risk/<id>/…`). The engagement routes (`/workspace/<id>/…`) refuse it,
  and the risk routes refuse an audit workspace.
- **API.** Every workspace route goes through `open_workspace`. A kind check
  there refuses a workspace of the wrong kind, the same way an unknown one
  is refused. Engagement routes require `audit`; the new `/risk/...` routes
  require `risk_assessment`. A test holds every router to declaring which
  kind it serves, so a new route cannot forget.
- **Agent.** The steering loop and the audit workflows are offered only in
  audit workspaces. A risk assessment workspace has its own workflow
  (`risk_assessment_workflow_v1`) and its own goal templates. The routing
  layer picks the workflow set from the workspace's kind, so an instruction
  typed there cannot start an audit capability.
- **What is shared.** Documents, imports, the assistant drawer, sign-off,
  telemetry and the debug console work in both kinds, because the risk
  assessment needs them too (top-down sources are documents).
