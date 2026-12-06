"""Authoritative audit workflow definition.

This module is the single source of truth for the audit lifecycle *structure*:
the workflow identity, its hash-identified metadata, the baseline capability
dependency graph, and the goal-template outcome sets. Capability modules attach
readiness, unit expansion, context, workers, and executors to the capability IDs
declared here; they do not redefine the edges.

The generic ``WorkflowRunner`` never imports this module — it receives a
capability registry by composition. Only the audit-domain composition in the
grouped ``capabilities`` package reads the graph.
"""

from __future__ import annotations

from ..workflow import canonical_sha1
from . import analysis as analysis_workflow
from . import documents as documents_workflow

# Authoritative workflow identity persisted on every audit run. Bumped to v3
# when the two-pass tests.drafted -> tests.specified flow merged into a
# single tests.specified capability (docs/test-capability-merge-plan.md).
WORKFLOW_ID = "audit_workflow_v3"

# The baseline audit dependency graph. Each capability ID maps to its direct
# dependencies in declaration order. Working papers, dashboard curation, and
# finding/report work all branch after ``results.rolled_up``, so the audit
# workflow is a DAG rather than a linear chain; those parallel branches are
# intentional.
#
# Phase 9 added the scoped document-analysis edge: ``planning.context_ready``
# depends on ``documents.analysis_generated`` so planning consumes generated
# analyses rather than falling back to raw document text. The three document
# capabilities are declared once, in :mod:`agent.workflows.documents` and
# :mod:`agent.capabilities.documents`; this graph reuses those declarations with
# the same edges rather than restating a second implementation. Document analysis
# is not a universal prerequisite: with no planning-relevant document in scope
# every document capability's readiness is satisfied and no unit expands, so an
# audit that carries no documents runs exactly as before.
#
# A full audit also schedules the exploratory data-analysis branch, through to
# the memo that branch produces. The full outcome set requests it before the
# planning outcomes, so the sequential workflow scheduler completes it before
# APM preparation and the memo exists by the time planning reads it. It is
# still *not* a dependency of either planning capability: an APM request on its
# own remains independent of data analysis, and planning consumes whatever
# analysis material exists rather than forcing it into being.
DEPENDENCIES: dict[str, tuple[str, ...]] = {
    # The head of the graph, and the one stage the agent never performs: an
    # auditor imports, and this capability only reports whether they have. It
    # earns an edge rather than living as a condition inside planning because
    # an engagement with nothing in it should say planning is waiting, not
    # offer to write a memorandum about nothing.
    "sources.imported": (),
    "documents.text_ready": documents_workflow.dependencies("documents.text_ready"),
    "documents.pages_transcribed": documents_workflow.dependencies(
        "documents.pages_transcribed"
    ),
    "documents.outline_ready": documents_workflow.dependencies(
        "documents.outline_ready"
    ),
    # What a document is *to this engagement*, read from its opening page. It
    # precedes the type because the type is only asked of evidence, and because
    # a category guessed from a filename put policy material under voucher
    # fields and left evidence out of scope entirely.
    "documents.categorized": documents_workflow.dependencies(
        "documents.categorized"
    ),
    "documents.segmented": documents_workflow.dependencies(
        "documents.segmented"
    ),
    "documents.types_classified": documents_workflow.dependencies(
        "documents.types_classified"
    ),
    "documents.evidence_read": documents_workflow.dependencies(
        "documents.evidence_read"
    ),
    "documents.schemas_stamped": documents_workflow.dependencies(
        "documents.schemas_stamped"
    ),
    "documents.analysis_chunks_ready": documents_workflow.dependencies(
        "documents.analysis_chunks_ready"
    ),
    "documents.analysis_groups_merged": documents_workflow.dependencies(
        "documents.analysis_groups_merged"
    ),
    "documents.analysis_generated": documents_workflow.dependencies(
        "documents.analysis_generated"
    ),
    "data.relationships_inferred": analysis_workflow.dependencies(
        "data.relationships_inferred"
    ),
    "data.join_utility_ready": analysis_workflow.dependencies(
        "data.join_utility_ready"
    ),
    "data.joins_ready": analysis_workflow.dependencies("data.joins_ready"),
    "analysis.profiled": analysis_workflow.dependencies("analysis.profiled"),
    "analysis.register_ready": ("data.joins_ready",),
    "analysis.definitions_ready": analysis_workflow.dependencies(
        "analysis.definitions_ready"
    ),
    "analysis.executed": ("analysis.definitions_ready", "analysis.profiled"),
    "analysis.summarized": analysis_workflow.dependencies("analysis.summarized"),
    "planning.context_ready": ("sources.imported", "documents.analysis_generated"),
    "planning.apm_ready": ("planning.context_ready",),
    # The shape of the process, read out of the memorandum before anything has
    # been extracted from a document. It needs the types this engagement holds
    # to name a step's document roles and the imported tables to name its
    # population, and nothing else — which is what lets it sit here, in front of
    # the matrix, rather than after the schemas with the field-level half.
    # What new evidence changes, if anything. Off every template and outside
    # ``FULL_AUDIT_OUTCOMES`` on purpose: it exists to be *asked for*, and a
    # capability that ran as part of a lifecycle request would be assessing
    # currency nobody asked about.
    #
    # It declares the two artifacts it compares against, which it could not do
    # while a scheduled dependency was itself a reason to rewrite: the edges
    # went in, a new document reached the document capabilities, and the
    # planning chain came with them — so asking "does this change the
    # memorandum?" rewrote the memorandum before answering. The edges are safe
    # now that only a declared parent moving causes rework. They buy what the
    # readiness check used to fake: an assessment cannot run before the things
    # it assesses exist, and a request for one on an unplanned engagement plans
    # it first rather than reporting itself blocked and stopping.
    "planning.change_assessed": ("planning.apm_ready", "planning.rcm_ready"),
    # Revisions an auditor asked for. No edges, deliberately: a revision is of
    # the artifact as it stands, and an edge would let a stale matrix be
    # redrafted first — a regeneration nobody asked for. Readiness refuses a
    # missing or out-of-date artifact instead.
    "planning.rcm_revised": (),
    "planning.apm_revised": (),
    # The cycle is designed whole, in one turn: the steps, the document roles
    # each holds, and the rules that link those documents — which field joins
    # which, which values must agree. The rules are written in the induced
    # field vocabulary, so the schemas come first. That puts the evidence read
    # in front of the matrix again, which the shape-only design had avoided;
    # the trade is a cycle that exists complete the moment it is drawn, rather
    # than one whose relationships waited on the matrix to ask for them and
    # never came where it did not. Which document field is which is a property
    # of the schemas, not of any requirement's wording.
    "planning.cycle_ready": (
        "planning.apm_ready",
        "sources.imported",
        "documents.types_classified",
        "documents.schemas_stamped",
    ),
    # Classification, not extraction. Both are cheap — page-one text and the
    # type of each document — and the matrix needs them: a row choosing an
    # evidence strategy has to know which record kinds this engagement actually
    # holds, or ``transaction_cycle`` is a guess about a corpus it never saw.
    #
    # There is no direct schema edge. A matrix row says a requirement needs
    # linked source records and stops; which fields answer it is chosen when
    # the row's tests are written, from the rules the cycle already holds. The
    # matrix is held stale against the cycle's shape (``planning:cycle``), not
    # its rules, which live in the ruleset store; a schema that moves re-runs
    # the cycle design, and the matrix follows only if the shape it returns
    # differs — which the turn is asked to avoid by reusing the step names the
    # matrix already groups its rows by.
    #
    # The cycle edge is a vocabulary: the shape's step names are what a row's
    # ``process`` is chosen from, so the matrix cannot invent a process
    # structure the engagement has not written down.
    "planning.rcm_ready": (
        "planning.apm_ready",
        "planning.cycle_ready",
        "documents.categorized",
        "documents.types_classified",
    ),
    # Approval is on the graph, and in ``permission`` mode it is a gate that
    # reports and never acts: the stage expands no unit, settles from its own
    # readiness, and the run carries on without a cycle. In ``auto`` mode the
    # auditor has delegated the run's approvals, so the stage approves the
    # rules the cycle design proposed and the cycle test becomes generatable.
    #
    # The edge into ``tests.specified`` is partial (``_PARTIAL_DEPENDENCIES``
    # in ``agent/audit_execution.py``) and must stay partial. Generation has
    # always been able to proceed without a cycle — it writes document-question
    # tests instead — and making an unapproved ruleset withhold every test in
    # the engagement would break permission-mode runs to serve auto-mode ones.
    "tests.cycle_ruleset_approved": ("planning.cycle_ready",),
    "tests.specified": ("planning.rcm_ready", "tests.cycle_ruleset_approved"),
    # Placing an exploratory procedure needs the matrix to place it in. It sits
    # after test generation so a promoted test is written against a matrix whose
    # own tests already exist, and before fieldwork so a promoted test is
    # executed with everything else — a procedure carried into a test and then
    # never run has not been carried anywhere.
    #
    # ``analysis.executed`` is deliberately *not* an edge here, for the reason
    # the memo is not an edge into planning: it would make exploratory analysis
    # a prerequisite of every request that reaches fieldwork, so asking for one
    # finding draft would schedule the whole branch. Ordering is not at risk
    # from leaving it out — the analysis capabilities are declared first in the
    # registry, so any closure containing them places them before
    # ``tests.specified``, and a closure that omits them has no procedure to
    # place. Readiness is satisfied when nothing is pending, which is exactly
    # the state of a workspace that ran no exploratory analysis.
    "tests.promoted_from_analysis": ("tests.specified",),
    "fieldwork.executed": ("tests.specified", "tests.promoted_from_analysis"),
    "results.rolled_up": ("fieldwork.executed",),
    # One model turn over every exception observation the roll-up left,
    # proposing which of them are one finding — before any is drafted. Nothing
    # it reads comes from a draft: the row, the test, the records each result
    # flagged and the overlaps between them all exist once the roll-up has run.
    # Asked after drafting instead, every member of a group was drafted, all
    # but one narrative discarded, and the lead redrafted from every member:
    # k + 1 drafting turns for what is now one.
    #
    # Proposal-only. An auto run accepts a same-condition group — the claim the
    # overlap table settles — and leaves a shared-cause group to the auditor;
    # a permission run asks. The decisions are marked on the observations.
    "findings.consolidated": ("results.rolled_up",),
    # Partial on ``findings.consolidated`` (``_PARTIAL_DEPENDENCIES``): an
    # undecided group must not withhold the drafts. Its members are drafted
    # one by one, and accepting it afterwards merges them.
    "findings.drafted": ("results.rolled_up", "findings.consolidated"),
    "working_papers.generated": ("results.rolled_up",),
    "report.working_draft": (
        "planning.apm_ready",
        "results.rolled_up",
        "findings.drafted",
    ),
    # Dashboard curation was a stage here once, and is not one now. Arranging
    # tiles over results the roll-up already produced changes how an engagement
    # is *read*, not what it establishes: no audit conclusion rests on it, and
    # nothing downstream ever took it as an input. It was already excluded from
    # verification's prerequisites for that reason, which left it a leaf the
    # full-audit template scheduled and nothing consumed — a step the auditor
    # was walked through for no evidential gain. The dashboard and its tiles are
    # untouched; only the obligation to arrange them mid-audit is gone.
    "audit.verified": (
        "working_papers.generated",
        "report.working_draft",
    ),
}

# Which capabilities write each artifact a capability declares in
# ``invalidate_on``. This is the other half of the invalidation model: the
# declaration says what a capability *reads*, and this says who *writes* it, so
# the scheduler can decide that a run already redrafting the memorandum has
# invalidated the matrix — without importing a single audit concept.
#
# It is deliberately not derived from ``Capability.produces``. Those are
# artifact *kinds* ("planning", "rcm"), several capabilities share one, and a
# run redrafting the planning context would then be read as invalidating the
# memorandum, the cycle and the matrix alike. The keys here are bases, which is
# a finer thing than a kind, and the mapping between them is a judgement this
# module owns rather than a projection anything can compute.
#
# An empty tuple is a statement, not an omission: nothing in the graph produces
# it, so nothing in a *run* can invalidate what reads it. ``sources``,
# ``tables`` and ``evidence`` are the auditor's own acts — importing a table or
# a document — and design decision 3 is that sources are not parents: a new
# voucher does not make a memorandum wrong. That is what keeps the fix from
# reintroducing the cascade through the hash door.
#
# ``validate_composition`` refuses an ``invalidate_on`` key that has no entry
# here and a producer that is not a registered capability, so a new key or a
# renamed capability fails at import rather than silently disabling rework.
BASIS_PRODUCERS: dict[str, tuple[str, ...]] = {
    "sources": (),
    "tables": (),
    "evidence": (),
    # The whole document chain, which keeps today's behaviour inside it: the
    # chain is linear and expands per document, so a new import already limits
    # the work to the new document rather than re-reading the corpus.
    "documents": documents_workflow.AUDIT_CAPABILITY_IDS,
    "joins": ("data.joins_ready",),
    "analyses": (
        "analysis.profiled",
        "analysis.register_ready",
        "analysis.definitions_ready",
        "analysis.executed",
    ),
    "planning:context": ("planning.context_ready",),
    "planning:apm": ("planning.apm_ready", "planning.apm_revised"),
    "planning:cycle": ("planning.cycle_ready",),
    "rcm": ("planning.rcm_ready", "planning.rcm_revised"),
    "test": ("tests.specified", "tests.promoted_from_analysis"),
    "execution": ("fieldwork.executed",),
    "rollup": ("results.rolled_up",),
    "observation": ("results.rolled_up",),
    "consolidation": ("findings.consolidated",),
    "findings": ("findings.drafted",),
    "outputs": ("working_papers.generated", "report.working_draft"),
}


# Complete-audit outcome set requested by "complete the audit" style goals. The
# transitive closure of these outcomes is the whole graph above.
FULL_AUDIT_OUTCOMES = [
    "analysis.summarized",
    "findings.drafted",
    "working_papers.generated",
    "report.working_draft",
    "audit.verified",
]

# Goal-template routing to requested outcome sets. Running one named Document
# Test is not an RCM workflow goal, so it is intentionally absent here: it is a
# request against the standalone ``doc_tests_workflow_v2`` graph, which reaches
# the same units through the same binder.
TEMPLATE_OUTCOMES: dict[str, list[str]] = {
    "full_audit_working_draft": FULL_AUDIT_OUTCOMES,
    "planning": [
        "planning.apm_ready",
        "planning.rcm_ready",
        "tests.specified",
    ],
    "apm_only": ["planning.apm_ready"],
    "rcm_only": ["planning.rcm_ready"],
    "apm_revision": ["planning.apm_revised"],
    "rcm_revision": ["planning.rcm_revised"],
    "finding_draft": ["findings.drafted"],
    "finding_consolidation": ["findings.consolidated"],
    # Preparing an RCM row's Document Tests is the ``tests.specified``
    # deliverable, not a document-test run.
    "document_test_preparation": ["tests.specified"],
    "report": ["report.working_draft", "audit.verified"],
}


def dependencies(capability_id: str) -> tuple[str, ...]:
    """Return the authoritative direct dependencies for a capability ID."""

    return DEPENDENCIES[capability_id]


def outcomes_for_template(template: str) -> list[str] | None:
    values = TEMPLATE_OUTCOMES.get(str(template or ""))
    return list(values) if values is not None else None


def definition_hash() -> str:
    """Hash-identify the authoritative audit workflow definition.

    The hash covers the workflow identity and the full normalized dependency
    graph and the basis-producer mapping that decides what a run's own writes
    invalidate, so any edge change, capability addition, reordering of a
    capability's dependencies, or change to which capability writes a basis
    changes the workflow definition hash. Behavior
    attached to capability IDs (readiness, workers, executors) is hashed
    separately at the capability level and is intentionally not folded in here.
    """

    return canonical_sha1(
        {
            "workflow_id": WORKFLOW_ID,
            "dependencies": {
                capability_id: list(deps)
                for capability_id, deps in DEPENDENCIES.items()
            },
            "basis_producers": {
                key: list(producers)
                for key, producers in BASIS_PRODUCERS.items()
            },
        }
    )
