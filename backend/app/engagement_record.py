"""The engagement record: every work product this engagement filed, in the
order each one reached its current state.

The chat transcript is where a run is *watched*. It is keyed by conversation,
it scrolls away, and a milestone card in it answers "what did this run do"
rather than "what does this engagement have". This module is the other
projection of the same records, keyed by the work product instead of by the
conversation: what was filed, what produced it, what it cost, and — where a
step was attempted more than once — how many attempts that took.

Nothing here is a new record. A milestone is already the deterministic,
idempotent projection a workflow stage writes when it settles (see
`agent.narration.milestone`); this module groups those by the artifact they
filed and joins them to the run that emitted them.

The record also runs forward. A stage that has never produced its work product is drawn as an entry the ledger has not written yet, and a stage that did produce one but left something open carries that debt on its own row. Between them they answer the question the record could not: what should happen next.

Counts come from the workspace as it stands, not from the milestone that
happened to be last. A milestone's metrics mix engagement state ("RCM rows: 28")
with the delta for that one run ("Drafts prepared: 1"), and the final
`findings.drafted` milestone on a real engagement reads "1" against a register
holding thirty-five. The record answers what the engagement holds.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from typing import Any

from . import (
    doc_tests,
    document_classification,
    documents as document_service,
    engagement,
    finding_consolidation,
    findings as findings_service,
    rcm_execution,
    report,
    requirement_registers,
    stage_status,
    working_papers,
)
from .agent import capabilities as audit_capabilities
from .agent import file_graph
from .agent import narration
from .agent import store
from .agent.capabilities.documents import has_generated_analysis
from .agent.workflows import audit as audit_workflow
from .agent.workflows import documents as documents_workflow
from .text import counted, verb
from .workspaces import Workspace

# --------------------------------------------------------------------------- #
# What the record draws, and what the graph already knows
# --------------------------------------------------------------------------- #
# The spine is the audit graph. `agent.workflows.audit` owns which stage waits
# for which, and every capability module owns a `readiness` function that tests
# its own output and says in a sentence what is left. Order, blocking, and that
# sentence are read from there rather than restated here: the restatement
# drifted once already, and `_blocked_by` records what that cost.
#
# What stays declared is what the graph has no opinion about. The graph's own
# titles name the capability — "Eligible finding drafts", "Executable test
# specifications" — which is what *runs*; an auditor opens a findings register
# and a test programme. Membership is declared for the same reason: document
# tests are their own workflow rather than a step of the audit plan, so no
# single closure contains everything the record should draw.
#
# `count` names a key in the tally built by `_counts`; None means the work
# product has no meaningful size to state. `destination` is the frontend
# navigation destination that opens it, kept in the vocabulary
# `useWorkspaceNavigation` already speaks. `headline` and `prompt` are the
# imperative a stage carries while its work product does not exist yet.
#
# `live_body` marks a stage whose milestone projection describes the workspace
# rather than the run that wrote it, so the record can recompute it — see
# `_live_bodies`. Not every projection does: some count the units a run
# scheduled or the rows it changed, and re-run with no run to describe those
# report zero. That is the test, and it is a cheap one — a delta over an empty
# run reads "0 scheduled tests" and "no new drafts", where a figure read from
# the workspace stays 22 rows, 54 tests, 30 findings.
#
# `live_status` takes the projection's status as well, for a
# stage whose status is decided by the artifact alone — an incomplete matrix, a
# row no test covers — rather than by how one run's units settled. Read from the
# milestone instead, the status is a photograph: the row stayed amber after the
# auditor had fixed what made it so. The report is the counter-example and is
# left off: its reconciliation flag exists only in the run, and a projection
# with no run always answers that none is pending.
_SPINE: dict[str, dict[str, Any]] = {
    # The head of the chain, and the only row the agent does not produce. Its
    # card opens nothing because there is no one Sources page: the two doors
    # below it go to the two catalogues the engagement actually keeps. When it
    # is empty it asks for an import rather than offering to run something,
    # which is what `action` is for — the assistant cannot import.
    "sources.imported": {
        "label": "Sources", "destination": "",
        "unit": "", "count": None,
        "headline": "Bring in the audit file",
        "action": "import",
        "links": (
            {"label": "Documents", "destination": "documents", "count": "documents"},
            {"label": "Tables", "destination": "data", "count": "tables"},
        ),
    },
    # Sized by the analyses that exist, never by the documents they would be
    # written about. Counting `documents` here read the import as the work:
    # eight files landed and the row drew "Document analyses — 8" in the colour
    # reserved for filed work, on an engagement whose own readiness block on the
    # same row said "8 documents have no generated analysis". A stage is held
    # when its work product exists, and an unanalysed document is not one.
    "documents.analysis_generated": {
        "label": "Document analyses", "destination": "documents",
        "unit": "document", "count": "document_analyses",
        "headline": "Analyse the imported documents",
        "prompt": "Analyse the documents.",
        # The documents graph forks at `documents.categorized`: prose ends here,
        # transaction evidence ends at `documents.schemas_stamped`, and the two
        # never reconverge. The row key alone closes over the prose branch and
        # reports satisfied over exactly the half it asked for — nine documents
        # classified on the treasury engagement, eight of them evidence, one
        # analysis filed, run completed with no warning.
        "outcomes": list(documents_workflow.FULL_DOCUMENT_OUTCOMES),
        # The evidence read is sequential, so a large corpus is a long run and
        # deferring it is a real thing to want. `planning.rcm_ready` depends on
        # `documents.schemas_stamped`, so the reading is still owed either way —
        # which is what the note has to say.
        "alternates": (
            {
                "label": "Planning documents only",
                "prompt": "Analyse the planning documents.",
                "outcomes": ["documents.analysis_generated"],
                "note": (
                    "Leaves transaction evidence unread — the RCM will read it "
                    "later."
                ),
            },
        ),
    },
    "analysis.executed": {
        "label": "Analysis library", "destination": "analysis",
        "unit": "analysis", "unit_plural": "analyses", "count": "analyses",
        "headline": "Analyse the imported tables",
        "prompt": "Analyse the imported tables.",
        # The one row whose button asks for more than the row is sized by. The
        # stage is held when the library exists, so `analyses` is what counts
        # it; but "analyse the imported tables" is answered by what the analysis
        # *found*, and the workflow's terminus for that request is the memo —
        # see `FULL_ANALYSIS_OUTCOMES`. Requesting the row key alone stopped the
        # run one stage short of the write-up, with nothing on the record to say
        # a summary was still owed.
        "outcomes": ["analysis.summarized"],
        # The bench beside the library. A query is not an artifact the
        # engagement holds — nothing is filed by running one — so it is marked
        # a tool and drawn as one, or the record would start claiming the
        # engagement holds a query.
        "links": ({"label": "Query", "destination": "query", "kind": "tool"},),
    },
    "planning.apm_ready": {
        "label": "Audit planning memorandum", "destination": "apm",
        "unit": "", "count": None,
        "headline": "Draft the audit planning memorandum",
        "prompt": "Draft the APM.", "live_body": True, "live_status": True,
    },
    "planning.cycle_ready": {
        "label": "Cycle design", "destination": "cycle",
        "unit": "step", "count": "cycle_steps",
        "headline": "Work out the steps of the cycle",
        "prompt": "Design the cycle.", "live_body": True,
    },
    "planning.rcm_ready": {
        "label": "Risk and control matrix", "destination": "rcm",
        "unit": "row", "count": "rcm",
        "headline": "Build the risk and control matrix",
        "prompt": "Generate the RCM.", "live_body": True, "live_status": True,
    },
    # The criteria a checklist or a gap assessment answers (framework 4d),
    # beside the matrix as the engagement's other source of criteria. Drawn
    # only where a register exists (`_hidden`), and never offered as a run:
    # one is made from a regulation, a workbook or by hand on its own page.
    "documents.requirements_registered": {
        "label": "Requirement registers", "destination": "registers",
        "unit": "register", "count": "registers", "readiness": False,
    },
    # Two registers, one programme. The row is sized by both — `tests` is the
    # data and document registers added together — so a single door to one of
    # them said 54 and opened 32. It gets the treatment `sources.imported`
    # gets: no door of its own, and one per register beside it, each carrying
    # the count that door actually leads to.
    "tests.specified": {
        "label": "Test programme", "destination": "",
        "unit": "test", "count": "tests",
        "headline": "Specify the tests each control needs",
        "prompt": "Draft the tests the RCM rows still need.",
        "live_body": True, "live_status": True,
        "links": (
            {"label": "Data tests", "destination": "data-tests", "count": "data_tests"},
            {"label": "Document tests", "destination": "doc-tests", "count": "document_tests"},
        ),
    },
    # Fieldwork schedules and rolls up tests another stage filed, so it has no
    # register of its own to size. Counting the document-test register here
    # claimed the same artifact twice, the second time with a number fieldwork
    # never produced.
    #
    # Its doors are counted by *results* for the same reason, never by the size
    # of the register they open: the programme above already states 22 document
    # tests, and repeating that figure on the row below would report an
    # engagement that has executed none of them as holding 22 results. `count`
    # over `total` is what fieldwork produced over what it was given, which is
    # the one number this row has of its own. It runs both registers, so it
    # draws a door to each — pointing only at the document tests hid half of
    # what the button beside it had just run.
    #
    # Those doors are also why there is no longer a `doc_tests.executed` row.
    # It stated the size of the document-test register beside the word
    # "results" — 8 specifications drawn as 8 results — and everything it was
    # kept for is on this row now: "Document tests 5/8" says the same thing
    # about the same register, in the place the button that runs them lives.
    # Its runs are read onto this row, not lost — see `_FILED_UNDER`.
    "fieldwork.executed": {
        "label": "Fieldwork results", "destination": "",
        "unit": "", "count": None,
        "headline": "Run the tests against the data and documents",
        "prompt": "Run the tests.",
        "live_body": True, "live_status": True,
        "links": (
            {
                "label": "Data tests", "destination": "data-tests",
                "count": "data_test_results", "total": "data_tests",
            },
            {
                "label": "Document tests", "destination": "doc-tests",
                "count": "document_test_results", "total": "document_tests",
            },
        ),
    },
    "results.rolled_up": {
        "label": "Control conclusions", "destination": "rcm",
        "unit": "row", "count": "rcm",
        "headline": "Roll the results up into control conclusions",
        "prompt": "Roll the test results up into control conclusions.",
        # Live status too: milestones filed before the projection stopped
        # calling exceptions an issue still say `completed_with_issues`, and
        # that photograph kept the row amber over a satisfied roll-up.
        "live_body": True, "live_status": True,
    },
    # The last of fieldwork: a paper documents what a row's tests found and
    # what was concluded, so the fieldwork is not closed until each row has
    # one. It had no row once, and verification, which requires the papers,
    # sat unmet with nothing on the record saying why. The papers are a tab on
    # each row's page, so the door is the matrix.
    "working_papers.generated": {
        "label": "Working papers", "destination": "rcm",
        "unit": "paper", "count": "working_papers",
        "headline": "Write a working paper for each control",
        "prompt": "Generate the working papers.",
    },
    # Live from the register rather than the projection, which reads only the
    # findings one run drafted: "Prepared 4 drafts" over a register of ten. Its
    # highlights were those drafts graded by severity, which the row counted as
    # flags — a critical finding is the register's content, not a defect in it.
    "findings.drafted": {
        "label": "Findings register", "destination": "findings",
        "unit": "finding", "count": "findings",
        "headline": "Draft findings from the exceptions",
        "prompt": "Draft findings.", "live_body": True,
    },
    "report.working_draft": {
        "label": "Report", "destination": "report",
        "unit": "", "count": None,
        "headline": "Write the report from the findings",
        "prompt": "Generate the report.", "live_body": True,
    },
    # Read-only: verification commits nothing, so there is no artifact whose
    # absence a reader could act on. It stays on the record as a row history can
    # attach to, and is never drawn as work the engagement owes. Its destination
    # is empty because there is genuinely nothing to open — it used to point at
    # the dashboard, which was neither its output nor anywhere it was explained.
    "audit.verified": {
        "label": "Verification", "destination": "",
        "unit": "", "count": None,
    },
}

# Where a milestone is read when the capability it names is not a row.
#
# Document tests are their own workflow, so a run started from the document-test
# register files against that workflow's capabilities — `doc_tests.executed`,
# which the ledger drew as its own row until the fieldwork row grew a door to
# each register, and `doc_tests.definitions_ready`, which never had one and was
# drawn labelless at the bottom of the ledger, below the write-up, as
# `_stages`' unplaced-row fallback draws anything it cannot name.
#
# Both have a row on the audit spine that is the same work: preparing document
# tests is the test programme, and running them is the fieldwork. Read onto it,
# they carry what a run uniquely owns — the attempts it cost, and, where one of
# them was the last thing to settle, the account it filed.
_FILED_UNDER = {
    "doc_tests.definitions_ready": "tests.specified",
    "doc_tests.executed": "fieldwork.executed",
    # A gap assessment fills a register's column: its account belongs on the
    # registers' row, not on a row of its own among the document reading.
    "documents.requirements_mapped": "documents.requirements_registered",
    # A checklist's scope is a column of the register, as a gap assessment is.
    "documents.checklist_scoped": "documents.requirements_registered",
}

# Part of drafting, not a step of its own. Finding consolidation runs ahead of
# the drafts and decides which exceptions are written up as one finding; what
# it leaves behind is the shape of the findings register, which the findings
# row already sizes, plus suggestions decided on the Findings page. A row for
# it read as a separate deliverable, and without a spine entry it was drawn by
# the unplaced-row fallback as a nameless row beside the findings. Its runs
# file nothing the record sizes, so they are left off the ledger entirely.
_OFF_SPINE = frozenset({"findings.consolidated"})

# A run whose status is one of these stopped early, so the wall clock between
# its start and its milestone is not time the agent spent working.
_SETTLED = ("completed", "completed_with_issues", "completed_with_open_items",
            "completed_with_failures")


def _counts(workspace: Workspace) -> dict[str, int]:
    """What the engagement holds right now, per work product."""
    document_tests = len(_document_tests(workspace))
    data_tests = len(workspace.data_tests)
    return {
        "documents": len(workspace.documents),
        "document_analyses": _document_analyses(workspace),
        "tables": len(workspace.table_names()),
        "analyses": len(workspace.analyses),
        "cycle_steps": len(
            ((workspace.planning or {}).get("cycle") or {}).get("steps") or []
        ),
        "rcm": len(workspace.rcm),
        "data_tests": data_tests,
        "document_tests": document_tests,
        "tests": data_tests + document_tests,
        # What ran, as against what was written. Only the fieldwork row reads
        # these, and only as the numerator of its doors — see `_results`.
        **_results(workspace),
        # The register as the Findings page counts it: a finding absorbed into
        # a consolidated lead is reported under that lead and is not a finding
        # of its own. Counting it drew "27 findings" over a page listing 15.
        "findings": sum(
            1 for item in workspace.findings
            if not finding_consolidation.is_absorbed(item)
        ),
        "working_papers": _working_papers(workspace),
        "registers": _registers(workspace),
    }


def _registers(workspace: Workspace) -> int:
    """How many requirement registers the engagement keeps; 0 where it cannot say."""
    try:
        return len(requirement_registers.registers(workspace))
    except Exception:
        return 0


def _working_papers(workspace: Workspace) -> int:
    """How many matrix rows have a working paper, by the readiness's own rule."""
    return _once("working_papers", lambda: sum(
        1 for row in workspace.rcm
        if working_papers.stored_rcm_paper(workspace, str(row.get("id") or "")) is not None
    ))


def _parsed(value: object) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


def _gap_ms(start: object, end: object) -> int | None:
    """Milliseconds between two stored timestamps, when both parse."""
    first, last = _parsed(start), _parsed(end)
    if first is None or last is None:
        return None
    delta = int((last - first).total_seconds() * 1000)
    return delta if delta >= 0 else None


def _milestone_rows(run: dict) -> list[dict]:
    """One row per milestone on a run, each carrying what it cost.

    A stage's cost is the wall clock from the moment the previous stage in the
    same run settled — or from the run starting, for the first — to the moment
    this one did. Two stages that settle in the same second give the second one
    zero, which is the honest reading: they finished together.
    """
    rows = []
    previous = run.get("started") or run.get("created")
    for milestone in run.get("milestones") or []:
        if not isinstance(milestone, dict):
            continue
        settled_at = milestone.get("created_at")
        elapsed = _gap_ms(previous, settled_at) if run.get("status") in _SETTLED else None
        rows.append({
            "milestone": milestone,
            "run_id": str(run.get("id") or ""),
            "at": settled_at,
            "elapsed_ms": elapsed,
        })
        previous = settled_at or previous
    return rows


def _latest_milestone(rows: list[dict]) -> dict:
    """The minimal state a concise ledger row reads from a stage's latest run."""
    ordered = sorted(rows, key=lambda row: str(row["at"] or ""))
    milestone = ordered[-1]["milestone"]
    return {
        "status": str(milestone.get("status") or ""),
        "summary": str(milestone.get("summary") or ""),
        "stats": list(milestone.get("stats") or []),
    }


# --------------------------------------------------------------------------- #
# What the engagement holds
# --------------------------------------------------------------------------- #
# Whether a row is owed is decided by the artifact, never by the run history.
# "No milestone" is emphatically not "not done": `report.working_draft` files no
# milestone on this repo's demo engagement while the workspace holds 78,000
# characters of report, and nine stages never narrate at all by design. Diffing
# the plan against the milestones would advertise both as work still owed — and
# on an engagement whose run folder has been lost, would advertise all of it.


def _report_markdown(workspace: Workspace) -> str:
    """Deliberately does not swallow: a presence test that cannot answer must
    raise, so `_holds` reads the stage as absent only when it really is, rather
    than inviting the reader to redo work that may already exist."""
    return str((report.hydrate(workspace) or {}).get("markdown") or "")


# --------------------------------------------------------------------------- #
# One call, one read
# --------------------------------------------------------------------------- #
# The presence tests are pure reads of the workspace as it stands, and the
# record asks several of them several times: `_pending` tests every stage, then
# `_blocked_by` re-tests each one's dependencies, and `_open_points` reads the
# roll-up again for the unread-conclusion debt. Nothing recorded that these had
# already been answered, so a six-table engagement with sixteen document tests
# rebuilt the cycle-item projection seventy times and re-validated the same
# evidence records thirty-eight thousand times — sixteen seconds to draw a
# record whose inputs never changed while it was being drawn.
#
# The two reads that cost anything are memoized for the life of one `record()`
# call and no longer: both read files outside the manifest, so a cache that
# outlived the call would answer for a workspace that has since been written
# to. This is the same bounded-lifetime argument `Workspace._table_signature_cache`
# makes, taken one scope tighter because a run mutates doc tests through an
# instance it keeps.
_MEMO: ContextVar[dict[str, Any] | None] = ContextVar("record_memo", default=None)


@contextmanager
def _one_read():
    """One pass over the workspace, reading each expensive thing once.

    The record's own memo answers repeated questions about the same tally.
    Underneath it, ``doc_tests.request_cache_scope`` is what makes reading
    capability readiness affordable at all: `_findings_ready` asks
    `support_issues` about every finding, and each of those resolves the known
    test ids by listing every document test, which materializes every cycle
    item from its evidence records. Thirty findings paid for that thirty times.
    Inside the scope the whole readiness projection costs 123ms rather than
    2131ms, measured on a 30-finding engagement.

    Documents need the same treatment for the same reason. Readiness sweeps
    every document once per capability, and each sweep re-read that document's
    classification sidecar and its cached extraction: 1,936 sidecar reads and
    2,112 extraction reads for 88 documents on one engagement. Both scopes hold
    only for this call, so a run that writes an assignment still sees it.
    """
    token = _MEMO.set({})
    try:
        with (
            doc_tests.request_cache_scope(),
            document_classification.request_cache_scope(),
            document_service.request_cache_scope(),
        ):
            yield
    finally:
        _MEMO.reset(token)


def _once(key: str, compute):
    """``compute()``'s value, computed at most once inside :func:`_one_read`.

    Outside one, every call recomputes: a stale answer is worse than a slow
    one, and nothing but the record needs this.
    """
    memo = _MEMO.get()
    if memo is None:
        return compute()
    if key not in memo:
        memo[key] = compute()
    return memo[key]


def _completion(workspace: Workspace) -> dict:
    # Over the record's own document-test index: building a second one for
    # the roll-up was most of the record's cost on an engagement with cycle
    # tests (every test loaded, its population resolved, and deep-copied).
    return _once(
        "completion",
        lambda: rcm_execution.completion(
            workspace, document_tests=_document_test_index(workspace)
        ),
    )


def _results(workspace: Workspace) -> dict[str, int]:
    """How many tests in each register hold a durable result.

    One walk, read by both the fieldwork row's doors and its presence test, so
    the number the row states and the colour it is drawn in cannot come from
    two different readings of what "ran" means.
    """
    def read() -> dict[str, int]:
        return {
            "data_test_results": sum(
                1 for item in workspace.data_tests
                if rcm_execution.data_test_has_durable_result(item)
            ),
            "document_test_results": sum(
                1 for item in _loaded_document_tests(workspace)
                if rcm_execution.doc_test_has_durable_result(item)
            ),
        }

    return _once("results", read)


def _fieldwork_ran(workspace: Workspace) -> bool:
    """Whether any test in either register has a durable result.

    Whether a test has run is `rcm_execution`'s question, and the answer is the
    result artifact — a document test's item executions, a data test's
    `last_run` — never the status beside it. Paraphrasing it here as "any status
    outside draft/ready" put `blocked` on the executed side of the line, and
    three document tests the runner had refused to start for want of evidence
    reported a whole engagement's fieldwork as done: 47 tests specified, not one
    result, and no Run button anywhere on the ledger to start them.

    Both registers, read directly rather than through
    `rcm_execution.test_manifest`, which covers only the tests linked to a row of
    the matrix: an executed test that is not linked yet is still a result the
    engagement holds, and fieldwork having run is not a claim about coverage.
    The predicate is the manifest's own, so the row and the readiness sentence
    beside it cannot disagree about what "ran" means.
    """
    return any(_results(workspace).values())


def _conclusions_set(workspace: Workspace) -> bool:
    """Whether the roll-up has concluded on the matrix.

    `rcm_execution.completion` owns what an unconcluded row is, and
    `_open_points` already reads it for the unread-conclusion debt. An empty
    matrix has nothing to conclude, which is not the same as the roll-up having
    run, so it is answered here rather than read as satisfied.
    """
    if not workspace.rcm:
        return False
    completion = _completion(workspace)
    return not (completion.get("rcm_without_conclusion") or [])


# Whether the engagement *holds* a work product, for the few stages whose
# artifact has no count to read. Everything else answers this with `_counts`.
#
# Deliberately not `Readiness.satisfied`, which answers a different question.
# Readiness is what the scheduler needs — whether a stage still has work to do —
# and on a register holding thirty findings with two observations still
# undrafted it reads "missing". It also cascades: `workflow_state` overwrites a
# capability's state with "blocked" when a dependency is unsatisfied, so a
# report of sixty thousand characters reads "blocked" because an earlier stage
# has residual work. The ledger asks what the engagement holds, and the honest
# answer to that is the artifact, not the schedule.
_HOLDS: dict[str, Any] = {
    # Either kind. A data-only engagement and a document-only one are both
    # real; requiring both would report an engagement as empty while it holds
    # everything it is going to.
    "sources.imported": lambda ws: bool(ws.documents or ws.table_names()),
    # ``None`` where there is nothing of that kind to analyse, which is the
    # answer the capabilities' own readiness gives: with no document in scope
    # `documents.analysis_generated` reads `satisfied`. Left to the count alone
    # both stages read as owed on an engagement carrying only the other kind of
    # source, and a documents-only engagement was offered a run over tables it
    # does not have. Not ``True`` either: a vacuous stage has filed nothing, and
    # saying it holds a work product puts a second entry in the totals of an
    # engagement that holds one.
    "analysis.executed":
        lambda ws: True if ws.analyses else (None if not ws.table_names() else False),
    "documents.analysis_generated":
        lambda ws: True if _document_analyses(ws) else (None if not ws.documents else False),
    "planning.apm_ready":
        lambda ws: bool(str((ws.planning or {}).get("apm_markdown") or "").strip()),
    "planning.cycle_ready":
        lambda ws: bool(((ws.planning or {}).get("cycle") or {}).get("steps")),
    "fieldwork.executed": _fieldwork_ran,
    "results.rolled_up": _conclusions_set,
    # Every row, not any: sized by its count alone, one paper over a matrix of
    # ten would read as filed, and verification would still refuse it.
    "working_papers.generated":
        lambda ws: bool(ws.rcm) and _working_papers(ws) == len(ws.rcm),
    "report.working_draft": lambda ws: bool(_report_markdown(ws).strip()),
    # The one stage held by its readiness. Verification commits nothing, so
    # there is no artifact to find: asked for one, it answered absent forever,
    # drew greyed over an engagement whose completion, report quality and
    # papers all passed, and kept the write-up phase from ever reading done.
    # Its readiness is exactly the check it makes, cascaded through the papers
    # and the report it requires.
    "audit.verified":
        lambda ws: (_readiness(ws).get("audit.verified") or {}).get("state") == "satisfied",
}

# What a stage's work product is called in a sentence about waiting for it.
# Only the wording lives here; which stage waits for which comes from the graph.
_NOUNS = {
    "sources.imported": "the sources",
    # Both analysis stages are prerequisites a reader can see and start — the
    # library and the per-document analyses are drawn on this ledger with their
    # own counts — so a stage waiting on one says which.
    "analysis.executed": "the analyses",
    "documents.analysis_generated": "the document analyses",
    "planning.apm_ready": "the memorandum",
    "planning.cycle_ready": "the cycle design",
    "planning.rcm_ready": "the matrix",
    "tests.specified": "the tests",
    "fieldwork.executed": "the test results",
    "results.rolled_up": "the conclusions",
    "findings.drafted": "the findings",
    "working_papers.generated": "the working papers",
    "report.working_draft": "the report",
}


def _document_test_index(workspace: Workspace):
    """The document-test register, read once and kept in both its shapes.

    `doc_tests.list_tests` returns summaries, which is everything counting and
    linking need and is what the register's size means. It is *not* enough to
    ask whether a test has run: a summary carries a status and `state_counts`
    but no ``items``, and a cycle test's result is only ever its items, so
    `rcm_execution.doc_test_has_durable_result` reads one as never executed
    however much work is behind it. The loaded records answer that, and both
    come out of one index so the count and the presence test cannot end up
    describing different objects.

    Loading every test on top of listing them is free here: `_completion`
    already builds this index inside the same `doc_tests.request_cache_scope`,
    and `load_test` is cached within it.
    """
    def read():
        try:
            return rcm_execution.document_test_index(workspace)
        except Exception:
            return rcm_execution.DocumentTestIndex(tests=(), by_rcm_id={}, summaries=())

    return _once("document_test_index", read)


def _document_tests(workspace: Workspace) -> list[dict]:
    """The register as summaries — what `_counts` sizes. Never handed to a
    presence test; see `_document_test_index`."""
    return list(_document_test_index(workspace).summaries)


def _loaded_document_tests(workspace: Workspace) -> tuple[dict, ...]:
    """The register as loaded records — the only shape that can say what ran."""
    return _document_test_index(workspace).tests


def _document_analyses(workspace: Workspace) -> int:
    """How many documents hold a generated analysis.

    The same test the capability's own readiness runs, rather than a second
    reading of what "analysed" means: the row's count and the sentence beside
    it are drawn from one answer, so they cannot disagree on screen again.

    Cheap enough to ask per document — each is a small index read that already
    degrades to "absent" on its own when the file is missing — and memoized for
    the life of one `record()` call, which `_readiness` then repeats for free
    inside the same `_one_read`.
    """
    return _once("document_analyses", lambda: sum(
        1 for item in workspace.documents
        if has_generated_analysis(workspace, str(item.get("id") or ""))
    ))


def _plan_order() -> dict[str, int]:
    """Stage order as the engagement plan declares it."""
    try:
        outcomes = engagement.plan_outcomes(engagement.DEFAULT_TEMPLATE)
    except Exception:
        return {}
    return {str(item.get("capability") or ""): index for index, item in enumerate(outcomes)}


def _positions() -> dict[str, float]:
    """Where each stage sits on the ledger.

    The plan's order wherever the plan has one. A capability it does not
    contain — document tests are their own workflow — takes the place just
    after the stage declared before it in `_SPINE`, which reads as the work it
    belongs beside. Sorting those last instead put a register of sixteen
    executed tests below the stages that have not run.

    A stage that depends on nothing is the exception. The plan's order for it is
    arbitrary — any topological sort may put a root anywhere before its
    dependents — and the closure happens to reach `sources.imported` after the
    whole analysis branch, which would file the evidence base below the analyses
    read out of it. A root therefore takes its declared place instead. Stages
    with real dependencies keep the plan's answer, which is why document
    analyses still sit where the plan runs them rather than where they are
    declared.
    """
    plan = _plan_order()
    positions: dict[str, float] = {}
    previous = -1.0
    for capability in _SPINE:
        placed = plan.get(capability)
        if placed is not None and not _dependencies(capability):
            previous = previous + 0.5
        elif placed is not None:
            previous = float(placed)
        else:
            previous = previous + 0.5
        positions[capability] = previous
    return positions


def _registered() -> frozenset[str]:
    """Every capability the workflows still declare, across all four graphs.

    Membership here is what separates a stage the *record* has not learned yet
    from one the product no longer has. Both are absent from `_SPINE`, and they
    want opposite treatment: a new stage must not vanish because the record is
    behind, and a retired one must not linger because a milestone remembers it.
    """
    try:
        return frozenset(
            capability.id
            for registry in audit_capabilities.REGISTRY_BY_WORKFLOW.values()
            for capability in registry.all()
        )
    except Exception:
        # Unable to tell the two apart, so keep everything: a stale row is a
        # smaller failure than losing a stage the record cannot name yet.
        return frozenset()


def _live_bodies(workspace: Workspace) -> dict[str, dict]:
    """Each stage's body, recomputed against the workspace as it stands.

    A milestone's body is a photograph. `planning.rcm_ready` filed "25 rows
    covering 4 processes" over a distribution of 0 critical, 22 high and 3
    medium; the matrix now holds 22 rows rated 5 high, 12 medium and 5 low.
    The count in the row's own artifact block was already read from the
    workspace, so the row stated 22 and then described 25 — the number and the
    sentence beside it disagreed on screen.

    This is the same projection the milestone was built from, re-run now, so
    nothing about how a matrix or a test register is read is restated here.

    Only what the projection derives from workspace state is taken: the
    sentence, the severity tally, and the rows it reads out. Metrics are left
    alone, because "Created 25, Updated 0, Preserved 0" describes one run's
    delta, and with no run to describe it would report zeros as though nothing
    had ever been made.
    """

    def read() -> dict[str, dict]:
        bodies: dict[str, dict] = {}
        # Read from the register, not a projection, so it does not wait on the
        # execution adapter below being constructible.
        try:
            bodies["fieldwork.executed"] = _fieldwork_body(workspace)
        except Exception:
            pass
        try:
            bodies["findings.drafted"] = _findings_body(workspace)
        except Exception:
            pass
        try:
            from .agent.audit_execution import AuditWorkflowExecution

            registry = audit_capabilities.REGISTRY_BY_WORKFLOW[audit_workflow.WORKFLOW_ID]
            execution = AuditWorkflowExecution(workspace, {}, None)
        except Exception:
            return bodies
        for capability_id in _SPINE:
            if capability_id in bodies:
                continue
            try:
                capability = registry.get(capability_id)
                body = execution.milestone_projection(workspace, {}, capability, {})
            except Exception:
                # A projection that cannot answer leaves the stage on its
                # milestone rather than blanking a row that has something true
                # to say, even if it is old.
                continue
            if isinstance(body, dict):
                bodies[capability_id] = body
        return bodies

    return _once("live_bodies", read)


def _fieldwork_body(workspace: Workspace) -> dict:
    """Fieldwork status and summary as the test register stands."""

    from .agent.capabilities.fieldwork import execution_state

    state = execution_state(workspace, {}, _document_test_index(workspace))
    total = sum(len(tests) for tests in state.values())
    owed = any(state[key] for key in ("blocked", "review", "pending"))
    done = len(state["done"])
    summary = f"{done} of {counted(total, 'test')} {verb(total, 'has', 'have')} a result."
    if owed:
        summary += " " + "; ".join(
            f"{counted(len(state[key]), 'test')} {phrase}"
            for key, phrase in (
                ("blocked", "blocked on evidence"),
                ("review", "awaiting review"),
                ("pending", "not run yet"),
            )
            if state[key]
        ) + "."
    return {
        "status": "completed_with_issues" if owed else "completed",
        "summary": summary,
    }


def _findings_body(workspace: Workspace) -> dict:
    """The findings register as it stands, sized the way `_counts` sizes it."""
    reportable = [
        item for item in workspace.findings
        if not finding_consolidation.is_absorbed(item)
    ]
    tally: dict[str, int] = {}
    for item in reportable:
        severity = str(item.get("severity") or "unspecified").casefold()
        tally[severity] = tally.get(severity, 0) + 1
    rank = {name: index for index, name in enumerate(findings_service.SEVERITIES)}
    distribution = ", ".join(
        f"{count} {severity}"
        for severity, count in sorted(
            tally.items(), key=lambda pair: (rank.get(pair[0], len(rank)), pair[0])
        )
    )
    return {
        "summary": (
            f"{counted(len(reportable), 'finding')} in the register"
            + (f": {distribution}." if distribution else ".")
        ),
    }


def _readiness(workspace: Workspace, *, serve_stale: bool = True) -> dict[str, dict]:
    """What every capability says about its own output.

    Four registries, because the record draws stages from more than one
    workflow: document tests are their own workflow rather than a step of the
    audit plan, so no single closure contains everything drawn here. Merged the
    way `assistant_chats` already merges them.

    Affordable only inside `_one_read`, which holds the document-test cache
    these readiness functions repeatedly fall through.

    Only the spine and what it depends on is asked. The ledger draws twelve
    rows; the four registries declare forty-six capabilities, and the full
    sweep ran every one of them — the disposition of every document test, the
    stamping of every schema — to fill rows that never read the answer. The
    closure keeps each drawn row's cascaded state exactly as the full sweep
    would have given it, because a state depends on nothing outside it.

    A registry that cannot answer is skipped rather than allowed to empty the
    row: state read from the workspace is the half of the record that has to
    survive when something else is missing.
    """

    def read() -> dict[str, dict]:
        if not stage_status.enabled(workspace.root):
            return _sweep(workspace)
        stored = stage_status.lookup(workspace.root)
        if stored.stages is not None and stored.current:
            return stored.stages
        if stored.stages is not None and serve_stale and stage_status.SERVE_STALE:
            # The last answer, said to be out of date, while the refresher
            # draws the next one — rather than holding the page on the sweep.
            memo = _MEMO.get()
            if memo is not None:
                memo["refreshing"] = True
            stage_status.schedule_refresh(workspace.root)
            return stored.stages
        return stage_status.refresh(workspace.root, lambda: _sweep(workspace))

    return _once("readiness" if serve_stale else "readiness:current", read)


def _swept() -> tuple[str, ...]:
    """What the sweep asks about: the drawn stages, and the outcomes the chat's
    suggestions read (``narration.readiness_outcomes``), so the chat reads the
    stored answer rather than running its own. Changing this set changes what
    a stored answer holds: bump ``stage_status.SWEEP_VERSION`` with it."""
    return tuple(dict.fromkeys((*_SPINE, *narration.readiness_outcomes())))


def _sweep(workspace: Workspace) -> dict[str, dict]:
    """The readiness of every drawn stage, from the four registries."""
    state: dict[str, dict] = {}
    drawn = _swept()
    for project in (
        audit_capabilities.workflow_state,
        audit_capabilities.analysis_workflow_state,
        audit_capabilities.documents_workflow_state,
        audit_capabilities.doc_tests_workflow_state,
    ):
        try:
            state.update(project(workspace, only=drawn))
        except Exception:
            continue
    return state


def compute_readiness(workspace: Workspace) -> dict[str, dict]:
    """:func:`_sweep` inside the read scope that makes it affordable.

    What :mod:`stage_status` stores. Never reads the store, so a refresh is
    always a real sweep.
    """
    with _one_read():
        return _sweep(workspace)


def stage_readiness(workspace: Workspace, *, serve_stale: bool = True) -> dict[str, dict]:
    """The drawn stages' readiness, from the store where it is kept.

    For a reader beside the record (``engagement_overview``, the chat's
    suggestions) that wants the same answer at the same price. ``serve_stale``
    off never hands back an out-of-date answer: the first reader after a change
    sweeps and stores, and every later one reads the store.
    """
    with _one_read():
        return _readiness(workspace, serve_stale=serve_stale)


def _dependencies(capability: str) -> tuple[str, ...]:
    """A stage's direct dependencies, from the graph that owns them."""
    try:
        return tuple(audit_workflow.dependencies(capability))
    except Exception:
        return ()


def _blocked_by(
    workspace: Workspace,
    capability: str,
    counts: dict[str, int],
    hidden: frozenset[str] = frozenset(),
) -> str:
    """Why a stage cannot start, or '' when nothing holds it.

    Read from the authoritative graph rather than restated here, the way the
    capability modules already read it. Restating drifted: the record had
    `findings.drafted` waiting on `tests.specified` while the graph had it
    waiting on `results.rolled_up`, so an engagement whose tests were specified
    and never run was invited to draft findings from exceptions that did not
    exist — and told nothing was blocking it.

    Only a dependency the record can test the presence of is reported. The rest
    are machine steps whose absence is not observable, and naming one would tell
    a reader to wait for something they cannot see or start.

    The walk goes *through* those machine steps rather than stopping at them,
    which is the difference between naming a blocker and losing it. The APM
    depends on `planning.context_ready`, which is not a row on this ledger; one
    hop found nothing nameable and the record told an engagement holding
    eighty-four unanalysed documents that nothing was blocking the memorandum.
    Two hops reach `documents.analysis_generated`, which is drawn, is counted,
    and is exactly what the reader has to run first.
    """
    waiting: list[str] = []
    seen: set[str] = set()

    def walk(target: str) -> None:
        for dependency in _dependencies(target):
            if dependency in seen:
                continue
            seen.add(dependency)
            # A stage the engagement does not keep (`_hidden`) is nothing to
            # wait for: a checklist engagement's tests do not wait on a matrix.
            if dependency in hidden:
                continue
            if dependency not in _NOUNS:
                # Unnameable. A stage the ledger does not draw at all is a
                # machine step standing between two things it does draw, so the
                # walk continues past it; one the ledger draws without a noun
                # has been left deliberately unnameable and ends the branch.
                if dependency not in _SPINE:
                    walk(dependency)
                continue
            # A presence test that cannot answer must not invent a blocker
            # either, so only a dependency known to be absent is named. A
            # dependency that is held ends the branch: what it was itself
            # waiting for stopped mattering when it was filed.
            if _holds(workspace, dependency, counts) is not False:
                continue
            noun = _NOUNS[dependency]
            if noun not in waiting:
                waiting.append(noun)

    walk(capability)
    if not waiting:
        return ""
    if len(waiting) == 1:
        return f"Waits for {waiting[0]}."
    return f"Waits for {', '.join(waiting[:-1])} and {waiting[-1]}."


def _rollup_awaits_auditor(workspace: Workspace) -> str:
    """Why the conclusions row is owed when no run can deliver it.

    A stage is normally owed *and* runnable: the work is absent and a run
    produces it. The conclusions row breaks that pair. It is owed while any row
    of the matrix has reached no conclusion, but the roll-up only ever concludes
    by adopting a Data Test's own verdict, so once none is left unadopted the
    button completes, changes nothing, and the row redraws exactly as it was.
    That is the same dead end the readiness fix closed one level down, arriving
    from the other side: the run is honest now, and the record is still asking
    for it.

    Said as a reason rather than a dependency. `_blocked_by` names stages this
    one waits for, and the conclusions row is not waiting on a stage — the tests
    ran, the results are in, and what is missing is somebody's judgment about
    what they mean.
    """
    try:
        rows = rcm_execution.conclusions_await_auditor(
            workspace,
            unconcluded=list(_completion(workspace).get("rcm_without_conclusion") or []),
            document_tests=_document_test_index(workspace),
        )
    except Exception:
        # A reason that cannot be computed must not invent one: the row falls
        # back to the ordinary owed-and-runnable pair rather than refusing a run
        # the reader may well need.
        return ""
    if not rows:
        return ""
    # A phrase, not a sentence: this lands in the meta cell beside the row,
    # where its neighbour reads "after the memorandum". What would close it is
    # the open point's job to say — the row has one line.
    return f"{counted(len(rows), 'row')} {verb(len(rows), 'needs', 'need')} your conclusion"


# Stages that can be owed without a run being able to deliver them. Only the
# conclusions row is one today; the hook exists because "owed" and "runnable"
# came apart there and the ledger had no way to say so.
_AWAITS_AUDITOR = {"results.rolled_up": _rollup_awaits_auditor}


def _awaits_auditor(workspace: Workspace, capability: str) -> str:
    hook = _AWAITS_AUDITOR.get(capability)
    return hook(workspace) if hook else ""


#: Rows about the matrix's own file, which an engagement that declared it
#: draws its criteria from elsewhere does not keep: the matrix, the cycle it is
#: written against, and a working paper per matrix row.
_MATRIX_ROWS = frozenset({"planning.cycle_ready", "planning.rcm_ready", "working_papers.generated"})


def _hidden(workspace: Workspace, counts: dict[str, int]) -> frozenset[str]:
    """Spine rows this engagement's files leave out (framework 4e).

    The record draws the files the report is reached through. Registers are
    drawn once one exists. The matrix's rows are left out only where the
    engagement *declared* criteria sources without it
    (``file_graph.excluded_outcomes``) — an undeclared engagement may simply
    not have drafted its matrix yet, and is drawn as a controls audit.
    """

    hidden: set[str] = set()
    if not counts.get("registers"):
        hidden.add("documents.requirements_registered")
    try:
        excluded = file_graph.excluded_outcomes(workspace)
    except Exception:
        excluded = frozenset()
    if "planning.rcm_ready" in excluded:
        hidden |= _MATRIX_ROWS
    return frozenset(hidden)


def _holds(workspace: Workspace, capability: str, counts: dict[str, int]) -> bool | None:
    """Whether the engagement holds this stage's work product.

    A count answers it wherever the work product is a register with a size.
    `_HOLDS` answers the rest and takes precedence: the conclusions row is
    sized by the matrix it concludes on, so twenty-two rows would otherwise
    read as twenty-two conclusions the moment the matrix existed.

    ``None`` is a third answer, and a load-bearing one. Two things give it: a
    presence test that raised does not know, and "does not know" must never
    collapse into "absent"; and a stage with nothing of its kind to work on has
    nothing to hold *and* nothing to owe. A row answering ``None`` is drawn
    without an invitation to run it and is counted among neither the work
    products held nor the work outstanding — which is right for both, because
    inviting an auditor to redo work that may already exist and inviting one to
    analyse documents they never imported are the same kind of mistake.
    """
    test = _HOLDS.get(capability)
    if test is not None:
        try:
            answer = test(workspace)
        except Exception:
            return None
        return None if answer is None else bool(answer)
    key = (_SPINE.get(capability) or {}).get("count")
    return bool(counts.get(key)) if key else False


def _inherited_reasons(readiness: dict[str, dict], capability: str) -> list[str]:
    """Why a stage blocked only by its dependencies is blocked.

    The graph marks a stage ``blocked`` whenever anything it depends on is
    unsatisfied, and leaves the stage's own reasons as they were — none, for a
    stage whose own work is complete. The record draws that as needing
    attention, so without this an analysis library whose every procedure had
    run sat amber with nothing beside it. The reason is the one given where the
    cascade starts: the first dependency that is unsatisfied on its own
    account rather than by inheritance.
    """
    seen: set[str] = set()
    pending = list((readiness.get(capability) or {}).get("blocking_on") or [])
    while pending:
        dependency = pending.pop(0)
        if dependency in seen:
            continue
        seen.add(dependency)
        state = readiness.get(dependency) or {}
        own = list(state.get("reasons") or [])
        if own:
            return own
        pending.extend(state.get("blocking_on") or [])
    return []


def _stages(
    workspace: Workspace,
    counts: dict[str, int],
    history: dict[str, dict],
    points: dict[str, list[dict]],
) -> list[dict]:
    """One row per work product, in plan order — the whole ledger.

    Every stage the record can draw appears every time, whether or not a run
    ever filed it. That is the difference between this and the two half-ledgers
    it replaces. A row used to exist because a milestone said so, which is why
    losing a run folder emptied a record whose workspace held eleven work
    products, why a stage that produced its artifact without narrating appeared
    in neither half, and why a stage that was *running* appeared in neither and
    had to be drawn by the caller from a published vocabulary.
    """
    order = _positions()
    readiness = _readiness(workspace)
    bodies = _live_bodies(workspace)
    hidden = _hidden(workspace, counts)
    rows = []
    for capability, spec in _SPINE.items():
        if capability in hidden:
            continue
        holds = _holds(workspace, capability, counts)
        # Only a stage known to be absent is owed. `None` — a presence test that
        # could not answer — is neither held nor owed.
        owed = holds is False
        blocked = _blocked_by(workspace, capability, counts, hidden) if owed else ""
        # A dependency outranks it: a stage waiting on earlier work is waiting
        # on that, whatever its own rows would need afterwards.
        if owed and not blocked:
            blocked = _awaits_auditor(workspace, capability)
        headline = str(spec.get("headline") or "")
        count_key = spec.get("count")
        # A row whose capability is one way of making its work product, and
        # not the only one, does not carry that capability's readiness: a
        # register written by hand is held, whatever making one from a
        # regulation would still need.
        state = (
            (readiness.get(capability) or {}) if spec.get("readiness", True)
            else {"state": "satisfied"} if holds is True else {}
        )
        reasons = (
            list(state.get("reasons") or []) or _inherited_reasons(readiness, capability)
            if spec.get("readiness", True) else []
        )
        unit = str(spec.get("unit") or "")
        # Live where the projection can answer, the milestone's own account
        # otherwise — a stage narrated by another workflow has no audit
        # projection, and its filed body is still true about what it filed.
        # A stage that holds nothing describes nothing: the live body of an
        # empty matrix is a sentence about zero rows, and the row already says
        # it has not run.
        past = (history.get(capability) or {}) if holds is True else {}
        body = (bodies.get(capability) or {}) if spec.get("live_body") and holds is True else {}
        rows.append({
            "id": f"stage:{capability}",
            "capability": capability,
            # Its place on the ledger, which is the plan's order where the plan
            # has one — see `_positions`.
            "order": order.get(capability),
            # Which of the audit phases the row is drawn under. The record
            # asks `engagement` rather than keeping a second table, so the phase
            # a stage sits in here and the phase the brief previews it in are
            # the same answer.
            "phase": engagement.phase_of_capability(capability),
            "held": holds is True,
            # Owed only where the record knows how to ask for it. Verification
            # commits nothing, so its absence is not something a reader could
            # act on, and it is never drawn as work outstanding.
            "runnable": bool(headline) and owed and not blocked,
            "headline": headline,
            "blocked_reason": blocked,
            # The row key is the outcome to request wherever the stage is
            # terminal for its own workflow. Where it is not, the spec declares
            # what the button asks for — see `analysis.executed` and
            # `documents.analysis_generated`. `alternates` is a narrower set the
            # auditor may pick deliberately; the primary click stays complete.
            "start": (
                {
                    "prompt": spec["prompt"],
                    "outcomes": list(spec.get("outcomes") or (capability,)),
                    "alternates": [
                        {
                            "label": str(alternate["label"]),
                            "prompt": str(alternate["prompt"]),
                            "outcomes": list(alternate["outcomes"]),
                            "note": str(alternate.get("note") or ""),
                        }
                        for alternate in spec.get("alternates") or ()
                    ],
                }
                if headline and owed and spec.get("prompt") else None
            ),
            # How this stage is begun. Everything the agent produces is "run";
            # "import" is the auditor's own act, and the shell owns the dialog
            # that performs it.
            "action": str(spec.get("action") or ("run" if headline else "")),
            # Doors beside the artifact card, for a stage that opens more than
            # one thing or offers a tool alongside what it filed.
            "links": [
                {
                    "label": str(link.get("label") or ""),
                    "destination": str(link.get("destination") or ""),
                    "count": counts.get(link["count"]) if link.get("count") else None,
                    # What the count is out of, where the two are different
                    # questions: fieldwork's doors state results over the
                    # register they ran, and "0" alone beside a programme of 22
                    # reads as an empty register rather than an unstarted one.
                    "total": counts.get(link["total"]) if link.get("total") else None,
                    "kind": str(link.get("kind") or "artifact"),
                }
                for link in spec.get("links") or ()
            ],
            "filed": {
                "label": spec.get("label") or capability,
                "destination": spec.get("destination") or "",
                "unit": unit,
                # Irregular plurals are declared beside the unit rather than
                # left to the caller, which produced "28 analysiss".
                "unit_plural": spec.get("unit_plural") or (f"{unit}s" if unit else ""),
                "count": counts.get(count_key) if count_key else None,
            },
            # The graph's own answer, carried rather than collapsed into
            # `held`: it says what is *left* where `held` says what exists, and
            # on a register that is thirty drafted and two short those are two
            # different sentences, both true.
            "readiness": {
                "state": str(state.get("state") or ""),
                "reasons": reasons,
                "details": {
                    key: value for key, value in state.items()
                    if key not in ("state", "reasons", "blocking_on")
                },
            },
            "status": str(
                (body.get("status") if body and spec.get("live_status") else "")
                or past.get("status")
                or ""
            ),
            "summary": str(body.get("summary") or past.get("summary") or ""),
            "stats": list(body["stats"] if "stats" in body else past.get("stats") or []),
            "open_points": points.get(capability, []),
        })
    rows.sort(key=lambda row: row["order"])

    # A stage the record has never heard of still filed something, and a reader
    # is better served by its own briefing than by its disappearance. It carries
    # no artifact block because nothing here knows what it produced or where to
    # open it, and it sits after the plan rather than inside it.
    #
    # A stage the *workflows* no longer declare is the other case and gets the
    # opposite answer. Dashboard curation was retired from the audit graph; a
    # milestone on an engagement that ran it while it existed must not keep
    # drawing a row for a step the product does not have any more.
    registered = _registered()
    for capability, filed in history.items():
        if capability in _SPINE or capability in _OFF_SPINE or capability not in registered:
            continue
        rows.append({
            "id": f"stage:{capability}",
            "capability": capability,
            "order": None,
            "phase": engagement.phase_of_capability(capability),
            "held": True,
            "runnable": False,
            "headline": "",
            "blocked_reason": "",
            "start": None,
            # Present and empty, not absent. Every row the record draws carries
            # the same keys, and a reader of one is entitled to the shape of
            # the others: the frontend reads `stage.links.length` unguarded,
            # because the contract says it is always a list. Omitting it here
            # emptied the whole Record view the first time an engagement filed
            # a stage outside the spine — working papers, before they had a
            # spine row of their own.
            "action": "",
            "links": [],
            "filed": None,
            "readiness": {"state": "", "reasons": [], "details": {}},
            "status": str(filed.get("status") or ""),
            "summary": str(filed.get("summary") or ""),
            "stats": list(filed.get("stats") or []),
            "open_points": points.get(capability, []),
        })
    return rows


# --------------------------------------------------------------------------- #
# What a filed stage left open
# --------------------------------------------------------------------------- #
# Rank is deliberate, and it puts review ahead of unstarted work. Running the
# next stage is something the agent does by itself in auto mode; reading what it
# decided is the one thing only a person can do, so that is what the record asks
# for first.
_OPEN_RANK = {
    "conclusions_await_auditor": 15,
    "tests_without_conclusion": 16,
    "unconfirmed_findings": 20,
    "run_confirmed_findings": 21,
    "draft_rcm": 30,
}


def _open_points(workspace: Workspace) -> list[dict]:
    """Debts left behind by stages that completed."""
    points: list[dict] = []
    try:
        completion = _completion(workspace)
    except Exception:
        completion = {}
    unconcluded_rows = list(completion.get("rcm_without_conclusion") or [])

    # Raised where the stage has stopped being runnable, so the row that can no
    # longer be pressed still says what would close it. Without this the ledger
    # draws the conclusions row as owed, offers nothing, and explains nothing.
    try:
        awaiting = rcm_execution.conclusions_await_auditor(
            workspace,
            unconcluded=unconcluded_rows,
            document_tests=_document_test_index(workspace),
        )
    except Exception:
        awaiting = []
    if awaiting:
        # Named, not counted. "One control cannot be concluded" is a true
        # sentence an auditor cannot act on: it says a row exists somewhere in a
        # matrix of thirty-two without saying which, and the row itself is not
        # where the work is — a control conclusion is derived from the
        # conclusions on its linked tests, so the matrix is the last place the
        # reader can do anything about it.
        shown = ", ".join(awaiting[:3])
        if len(awaiting) > 3:
            shown += f" and {len(awaiting) - 3} more"
        points.append({
            "key": "conclusions_await_auditor",
            "capability": "results.rolled_up",
            "message": (
                f"{counted(len(awaiting), 'control')} "
                f"{verb(len(awaiting), 'has', 'have')} reached no conclusion: "
                f"{shown}. Conclude the tests linked to "
                f"{'it' if len(awaiting) == 1 else 'each'}, or state a scope "
                "limitation on them."
            ),
            "action": "Open the rows",
            "destination": "rcm",
        })

    # A row concludes from any one of its tests, so a completed test left
    # without a conclusion of its own disappears behind a sibling that has one.
    # Completion still counts it, and it alone kept the procurement report
    # preliminary under a record that drew every conclusion as filed. Tests on a
    # row the point above already names are left to it: that line asks for the
    # same conclusion.
    blank = list(dict.fromkeys(
        str(item["test_id"])
        for item in completion.get("blank_conclusions") or []
        if item.get("rcm_id") not in unconcluded_rows
    ))
    if blank:
        shown = ", ".join(blank[:3])
        if len(blank) > 3:
            shown += f" and {len(blank) - 3} more"
        data_test_ids = {str(test.get("id")) for test in workspace.data_tests}
        is_data = [test_id in data_test_ids for test_id in blank]
        points.append({
            "key": "tests_without_conclusion",
            "capability": "results.rolled_up",
            "message": (
                f"{counted(len(blank), 'test')} without conclusion: {shown}. "
                "Set a control conclusion on "
                f"{'it' if len(blank) == 1 else 'each'}; "
                "until then the report stays a preliminary draft."
            ),
            "action": "Open the tests",
            # One register when they share one, the matrix that links both
            # otherwise.
            "destination": (
                "data-tests" if all(is_data)
                else "doc-tests" if not any(is_data)
                else "rcm"
            ),
        })

    # The findings row carries one debt: confirmation. Only a confirmed finding
    # reaches the report at all -- `report.build_context` carries
    # `auditor_confirmed` findings and no others -- so an unconfirmed register
    # produces a report that states no findings were identified over one
    # holding twenty-four.
    #
    # Root causes and management responses are not asked for here. They are
    # the Findings page's own completeness check, and a card restating it on
    # every register that had not collected responses yet read as a defect in
    # the register rather than the next conversation with management.
    #
    # Counted over the findings the report can carry. A finding absorbed into a
    # consolidated lead is reported through that lead and never on its own, so
    # confirming it changes nothing. Counting the absorbed ones read "12 of 27
    # findings are not confirmed" on a register whose every reportable finding
    # was confirmed — the twelve were exactly the absorbed ones.
    reportable = [
        item for item in workspace.findings
        if not finding_consolidation.is_absorbed(item)
    ]
    unconfirmed = [item for item in reportable if not item.get("auditor_confirmed")]
    if unconfirmed:
        points.append({
            "key": "unconfirmed_findings",
            "capability": "findings.drafted",
            "message": (
                f"{len(unconfirmed)} of {len(reportable)} findings are "
                "not confirmed for reporting"
                # Only true while nothing has been confirmed. On a part-confirmed
                # register the report carries the rest, so the sentence says what
                # is being left out rather than claiming the report is empty.
                + (" — the report will carry none of them."
                   if len(unconfirmed) == len(reportable)
                   else " and will be left out of the report.")
            ),
            "action": "Confirm findings",
            "destination": "findings",
        })

    # A finding an auto-mode run confirmed reaches the report, but nobody has
    # read it yet. That is the delegation working, not a defect, and it stays
    # a debt until a person confirms the finding for themselves.
    delegated = [
        item for item in reportable
        if item.get("auditor_confirmed") and item.get("confirmed_by_kind") == "agent"
    ]
    if delegated:
        points.append({
            "key": "run_confirmed_findings",
            "capability": "findings.drafted",
            "message": (
                f"{len(delegated)} of {len(reportable)} findings were confirmed "
                "by an auto-mode run and await an auditor's review"
            ),
            "action": "Review findings",
            "destination": "findings",
        })

    # The matrix is reviewed as a whole: a matrix with any row not reviewed,
    # or reviewed and edited since, is one review owed, not a count of rows.
    from . import rcm_files
    from .sign_off import rcm_row_sha1

    titles = {
        str(record.get("id")): str(record.get("title") or rcm_files.DEFAULT_TITLE)
        for record in (getattr(workspace, "rcm_files", None) or [])
    }
    by_matrix: dict[str, list[dict]] = {}
    for row in workspace.rcm:
        by_matrix.setdefault(rcm_files.instance_of(row), []).append(row)
    owed = []
    for instance, rows in by_matrix.items():
        reviewed = [row for row in rows if str(row.get("review_status") or "") == "reviewed"]
        moved = any(
            row.get("reviewed_sha1") and row.get("reviewed_sha1") != rcm_row_sha1(row)
            for row in reviewed
        )
        if moved or len(reviewed) < len(rows):
            matrix = {"title": titles.get(instance, rcm_files.DEFAULT_TITLE)}
            owed.append((matrix, "changed_since" if moved else "open"))
    if owed:
        names = ", ".join(str(matrix["title"]) for matrix, _state in owed)
        moved = any(state == "changed_since" for _matrix, state in owed)
        points.append({
            "key": "draft_rcm",
            "capability": "planning.rcm_ready",
            "message": (
                (f"{len(owed)} matrices have" if len(owed) > 1 else "The matrix has")
                + (" changed since review" if moved else " not been reviewed")
                + (f": {names}." if len(owed) > 1 else ".")
            ),
            "action": "Review matrix",
            "destination": "rcm",
        })

    return sorted(points, key=lambda point: _OPEN_RANK.get(point["key"], 99))


def record(workspace: Workspace) -> dict:
    """Every work product the engagement filed, oldest settlement first."""
    with _one_read():
        runs = store.list_runs(workspace)
        counts = _counts(workspace)

        by_capability: dict[str, list[dict]] = {}
        contributing: set[str] = set()
        for summary in runs:
            # `list_runs` drops the milestone payload, so the full record is the
            # only place the briefings live.
            try:
                run = store.load_run(workspace, str(summary.get("id") or ""))
            except Exception:
                continue
            for row in _milestone_rows(run):
                capability = str(row["milestone"].get("capability") or "").strip()
                if not capability:
                    continue
                capability = _FILED_UNDER.get(capability, capability)
                by_capability.setdefault(capability, []).append(row)
                contributing.add(row["run_id"])

        latest_by_capability = {
            capability: _latest_milestone(rows)
            for capability, rows in by_capability.items()
        }
        points = _open_points(workspace)
        by_capability_point: dict[str, list[dict]] = {}
        for point in points:
            by_capability_point.setdefault(point["capability"], []).append(point)

        stages = _stages(workspace, counts, latest_by_capability, by_capability_point)
        # Every debt now has a row to sit on: the stage that owes it is drawn
        # whether or not it ever filed. `orphaned_points` existed because a debt
        # could outlive the only row that would have carried it.
        held = [stage for stage in stages if stage["held"]]

        # Review outranks unstarted work — see `_OPEN_RANK`.
        first_runnable = next((row for row in stages if row["runnable"]), None)
        upcoming = points[0] if points else None
        next_step = (
            {"kind": "open_point", **upcoming} if upcoming
            else {"kind": "stage", **first_runnable} if first_runnable
            else None
        )

        drawn_capabilities = {stage["capability"] for stage in stages}
        settled_rows = [
            row
            for capability, rows in by_capability.items()
            if capability in drawn_capabilities
            for row in rows
        ]
        measured = [
            row["elapsed_ms"] for row in settled_rows if row["elapsed_ms"] is not None
        ]
        timeline = sorted(str(row["at"] or "") for row in settled_rows if row.get("at"))
        # The sections the view draws, in plan order, and only the ones this
        # engagement actually has stages for. The frontend groups by this list
        # rather than by a copy of the titles, so a phase renamed or reordered
        # here moves on the screen without a second edit.
        present = {stage["phase"] for stage in stages}
        phases = [
            {"id": phase["id"], "title": phase["title"], "summary": phase["summary"]}
            for phase in engagement.PLAN_PHASES
            if phase["id"] in present
        ]
        return {
            "stages": stages,
            "phases": phases,
            "open_points": points,
            "next": next_step,
            "counts": counts,
            "totals": {
                # What the engagement holds, which is no longer the same as what
                # a run was seen to file: a stage whose runs are gone still holds
                # its work product, and says so.
                "work_products": len(held),
                "runs": len(runs),
                # A run that committed nothing filed nothing; saying so is more
                # honest than a record that silently drops a third of the history.
                "runs_that_filed": len(contributing),
                "attempts": len(settled_rows),
                "elapsed_ms": sum(measured) if measured else None,
                "first_at": timeline[0] if timeline else None,
                "last_at": timeline[-1] if timeline else None,
            },
            # The stage states above are the last stored answer and a newer
            # one is being drawn; the page asks again rather than waiting.
            "refreshing": bool((_MEMO.get() or {}).get("refreshing")),
        }
