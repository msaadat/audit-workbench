"""Audit-side composition of the domain-neutral capability scheduler.

Every audit capability is bound to a native scheduler path here: a per-unit
pipeline binding for the model-backed ones and a per-unit deterministic
computation for the rest. This module owns only the audit-shaped glue the
scheduler must not know about — which worker and executor a unit uses, the
declared context scope it resolves, the approval items an auditor sees, the
post-commit bookkeeping, the declared checkpoint handlers, and the audit
completion projection.

The class still inherits ``ActionExecution`` for the shared task, artifact, and
approval helpers that Phase 12 consolidates; it no longer implements any stage
handler.
"""

from __future__ import annotations

import re
import threading
import uuid
from collections.abc import Mapping

from .. import (
    analysis_memos,
    cycle_measurement,
    finding_consolidation,
    findings as findings_module,
    markdown_sections,
    planning_delta,
    planning_revision,
    cycle_rulesets,
    cycle_vouching,
    doc_tests,
    document_analysis,
    document_classification,
    rcm_execution,
    rcm_files,
    report,
)
from ..text import counted, verb
from ..workspace_transactions import parent_hashes
from ..planning_cycle import cycle_process_names, cycle_record_coverage
from ..workspaces import (
    Workspace,
    WorkspaceConflict,
    WorkspaceError,
    slugify,
)
from . import capabilities as audit_capabilities
from . import data_map, narration, store, workflow
from .action_execution import ActionExecution
from .analysis_execution import AnalysisWorkflowExecution
from .capabilities.analysis import (
    ANALYSIS_SCOPE_CHECKPOINT,
    STAGE_CHECKPOINTS as ANALYSIS_STAGE_CHECKPOINTS,
)
from .capabilities.documents import (
    DOCUMENT_SCOPE_CHECKPOINT,
    STAGE_CHECKPOINTS as DOCUMENT_STAGE_CHECKPOINTS,
    analysis_unit_specs,
    section_note_completion_allowance,
    corpus_scope,
    resolve_document_scope,
    transcription_plan,
)
from .capabilities import planning as planning_capabilities
from .capabilities import reporting as reporting_capabilities
from .capabilities import tests as test_capabilities
from .capabilities._shared import (
    named_observation_ids,
    named_test_ids_for_row,
    narrows_rows,
    target_rcm_ids,
)
from .capabilities.doc_tests import assessment_pairs
from .doc_tests_execution import DOC_TEST_UNIT_HEADROOM, bind_document_test_unit
from .documents_execution import (
    DocumentWorkflowExecution,
    build_document_capability_executions,
)
from .context import (
    ContextResolver,
    apm_document_methodology_scope,
    apm_table_profile_candidates,
    cycle_scope,
    delta_review_scope,
    finding_consolidation_scope,
    flags_identical_records,
    finding_draft_scope,
    planning_context_scope,
    apm_revision_scope,
    rcm_revision_scope,
    rcm_scope,
    test_generate_scope,
    test_generate_shared_candidates,
)
from .executors import EXECUTORS
from .executors.fieldwork import (
    adopt_pending_conclusions,
    roll_up_results,
    run_data_test,
    untested_populations,
)
from .executors.planning import (
    APM_ARTIFACT_REF,
    AUDITOR_EDIT_PRESERVED,
    CYCLE_EDIT_PRESERVED,
    ApmExecutorTarget,
    ApmRevisionExecutorTarget,
    CycleExecutorTarget,
    DeltaExecutorTarget,
    PlanningContextExecutorTarget,
    RcmExecutorTarget,
    RcmRevisionExecutorTarget,
)
from .executors.tests import TestGenerateExecutorTarget
from .executors.reporting import (
    VERIFICATION_REF,
    FindingExecutorTarget,
    generate_report_draft,
    generate_working_paper,
    output_issues,
    verify_audit,
)
from .execution_support import (
    refresh_workspace,
    resolve_context,
    stage_checkpoint,
    workflow_scope,
)
from .runtime import (
    BoundUnitPipeline,
    Cancelled,
    CapabilityExecution,
    DeterministicUnitResult,
    FinishProjection,
    RunRuntime,
    UnitPipeline,
    UnitPipelineRequest,
    UnitSidecarStore,
    WorkflowRunner,
    first_unit_error,
    fold_terminal_status,
    unsettled_capabilities,
)
from .workers import WORKERS
from .workers import planning as planning_workers

# --------------------------------------------------------------------------- #
# Milestone highlights
# --------------------------------------------------------------------------- #
# A milestone carries at most three highlights, which is a constraint worth
# keeping: the point is the two or three things an auditor would say out loud
# when handing the work over, not a second copy of the artifact. Everything
# below is derived from durable local state, so a briefing never asserts
# anything the workspace cannot already show.
# Stages that deliberately file no milestone: machine steps whose completion is
# not an audit deliverable. `engagement_record` reads this too — a stage that
# never narrates must not be drawn as work still owed.
UNNARRATED_CAPABILITIES = frozenset({
    # Nobody ran it: the auditor imported, and a stage that reports what they
    # did has nothing of its own to narrate.
    "sources.imported",
    "documents.text_ready",
    "documents.pages_transcribed",
    "documents.outline_ready",
    "documents.analysis_chunks_ready",
    "documents.analysis_groups_merged",
    "documents.analysis_generated",
    "data.relationships_inferred",
    "data.joins_ready",
    "analysis.register_ready",
    "analysis.definitions_ready",
    "analysis.executed",
    "planning.context_ready",
})

HIGHLIGHT_LIMIT = 3

# Planning reads the governing material. Ordering by how directly a category
# establishes control criteria puts the policy that sets the rule above the
# meeting that discussed it.
# Most authoritative first. The four planning categories, in the order an
# auditor would weigh them: what the entity is required to do from outside, what
# it says it must do, what its board decided, then everything else it agreed or
# was told. Regulation leads because a policy is tested against it, never the
# reverse.
_PLANNING_CATEGORY_RANK = {
    "regulation": 0,
    "policy": 1,
    "minutes": 2,
    "background": 3,
}


def _planning_documents(workspace: Workspace) -> list[dict]:
    """The governing documents planning rests on, most authoritative first."""
    return sorted(
        (
            item for item in workspace.documents
            if str(item.get("category") or "") in _PLANNING_CATEGORY_RANK
        ),
        key=lambda item: (
            _PLANNING_CATEGORY_RANK[str(item.get("category"))],
            str(item.get("source") or item.get("title") or "").casefold(),
        ),
    )


_SEVERITY_RANK = {"critical": 0, "high": 1, "medium": 2, "low": 3}


def _lead_sentence(text: str, *, section: str = "") -> str:
    """The first sentence of a block, optionally of one Markdown section.

    Findings carry their condition, criteria and cause under headings in one
    narrative; a briefing wants the condition's opening line and nothing else.
    """
    body = str(text or "")
    if section:
        lines: list[str] = []
        capturing = False
        for line in body.splitlines():
            stripped = line.strip()
            if stripped.startswith("#"):
                if capturing:
                    break
                capturing = section.casefold() in stripped.casefold()
                continue
            if capturing and stripped:
                lines.append(stripped)
        body = " ".join(lines)
    body = " ".join(body.split())
    if not body:
        return ""
    return re.split(r"(?<=[.!?])\s+", body, maxsplit=1)[0].strip()


def _rcm_label(row: Mapping) -> str:
    """What to call an RCM row in one line."""
    for field in ("risk", "risk_description", "control", "process"):
        value = _lead_sentence(str(row.get(field) or ""))
        if value:
            return value
    return str(row.get("id") or "RCM row")


def _rating(row: Mapping) -> str:
    return str(row.get("risk_rating") or "").casefold()


def _incomplete(row: Mapping) -> bool:
    """A row with no risk or no control cannot support coverage either way."""
    return not str(row.get("risk") or row.get("risk_description") or "").strip() or not str(
        row.get("control") or row.get("control_description") or ""
    ).strip()


def _processes(rows: list[dict]) -> list[str]:
    return list(dict.fromkeys(
        str(row.get("process") or "").strip() for row in rows if str(row.get("process") or "").strip()
    ))


def _rating_tally(by_rating: dict[str, list[dict]], incomplete: list[dict]) -> list[dict]:
    """The severity distribution, as a strip a reader takes in at a glance.

    Critical and high are stated even at zero — "no critical risks" is a
    finding about the matrix, not an absence worth hiding — while medium and
    low appear only where the matrix has them, so a two-tier engagement is not
    padded out to four.
    """
    tally = [
        {"label": rating, "value": len(by_rating.get(rating, [])), "severity": severity}
        for rating, severity in (
            ("critical", "error"), ("high", "warning"),
            ("medium", "info"), ("low", "info"),
        )
        if by_rating.get(rating) or rating in {"critical", "high"}
    ]
    if incomplete:
        tally.append(
            {"label": "incomplete", "value": len(incomplete), "severity": "error"}
        )
    return tally


def _conclusion_tally(rollups: list[Mapping]) -> list[dict]:
    """The rolled-up matrix as a distribution: rows with exceptions, rows that passed.

    Read before any single row, the same way the matrix's rating tally is. A
    row whose linked work has not completed is neither, and is stated only
    where there is one, so a fully tested matrix reads as two numbers.
    """
    excepted = passed = untested = 0
    for rollup in rollups:
        if int(rollup.get("exceptions") or 0) or int(rollup.get("failed") or 0):
            excepted += 1
        elif int(rollup.get("completed") or 0):
            passed += 1
        else:
            untested += 1
    tally = [
        {"label": "with exceptions", "value": excepted, "severity": "warning"},
        {"label": "passed", "value": passed, "severity": "info"},
    ]
    if untested:
        tally.append({"label": "not tested", "value": untested, "severity": "info"})
    return tally


def _rcm_row_highlight(row: Mapping) -> dict:
    """One row read out in full: the risk, then what is relied on against it."""
    control = _lead_sentence(str(row.get("control") or row.get("control_description") or ""))
    process = str(row.get("process") or "").strip()
    return {
        "severity": "error" if _rating(row) == "critical" else "warning",
        "label": _rcm_label(row),
        "detail": " — ".join(part for part in (process, control) if part),
        "artifact_ref": f"rcm:{row.get('id')}",
    }


def _rcm_highlights(
    critical: list[dict], high: list[dict], incomplete: list[dict]
) -> list[dict]:
    """Critical rows read out, everything else severe counted underneath them.

    Three rows quoted at equal weight said nothing about which mattered, and
    where a matrix had incomplete rows they took every slot and the critical
    risks vanished from the milestone entirely. The incomplete count is rolled
    into one line so it can never do that again.
    """
    highlights: list[dict] = []
    if incomplete:
        highlights.append({
            "severity": "error",
            "label": (
                f"{counted(len(incomplete), 'row')} "
                f"{verb(len(incomplete), 'has', 'have')} no risk or control description"
            ),
            "detail": "Neither side of the pairing is stated, so the row cannot be tested.",
            "artifact_ref": f"rcm:{incomplete[0].get('id')}",
        })
    # Critical rows are the ones worth reading. Where a matrix has none, the
    # high rows lead instead — an empty list of exemplars is worse than a
    # slightly less severe one.
    severe = critical + high
    slots = max(0, HIGHLIGHT_LIMIT - len(highlights) - 1)
    detailed = (critical or high)[:slots]
    named = {str(row.get("id") or "") for row in detailed}
    highlights.extend(_rcm_row_highlight(row) for row in detailed)
    remaining = [row for row in severe if str(row.get("id") or "") not in named]
    if remaining:
        tiers = sorted(
            {_rating(row) for row in remaining},
            key=lambda rating: _SEVERITY_RANK.get(rating, 9),
        )
        processes = _processes(remaining)
        highlights.append({
            "severity": "warning",
            "label": (
                f"{counted(len(remaining), 'further row')} rated "
                f"{' or '.join(tiers)}"
                if detailed else
                f"{counted(len(remaining), 'row')} rated {' or '.join(tiers)}"
            ),
            "detail": ", ".join(processes[:4]) + ("…" if len(processes) > 4 else ""),
            "artifact_ref": "rcm",
        })
    return highlights[:HIGHLIGHT_LIMIT]


def _quoted_headings(headings: list[str]) -> str:
    """"Key risks and planned response", from the casefolded heading keys."""
    named = [f"\u201c{heading[:1].upper()}{heading[1:]}\u201d" for heading in headings if heading]
    if len(named) <= 1:
        return named[0] if named else "its risk section"
    return f"{', '.join(named[:-1])} and {named[-1]}"


def _matters_sentence(matters: list[str] | None) -> str:
    """What the memorandum says it still owes.

    ``None`` and ``[]`` are different answers and are stated differently: a
    memorandum drafted before the template carried a section for matters was
    never asked, and reporting it as a plan with nothing outstanding would be a
    claim it never made.
    """
    if matters is None:
        return (
            "It has no section for matters left open, so nothing was recorded "
            "as outstanding."
        )
    if not matters:
        return "It records nothing outstanding."
    return (
        f"{counted(len(matters), 'matter')} {verb(len(matters), 'is', 'are')} "
        "recorded to confirm before the plan is relied on."
    )


# A matter is routinely written as one sentence whose clause after the
# semicolon is exactly the "why this has to be resolved" half — "the extracts
# lack version metadata, so the current versions are assumptions to be
# confirmed". Splitting there is what keeps the highlight a scannable line with
# a reason under it rather than one 190-character label.
_CLAUSE_END = re.compile(r";\s+")


def _split_note(text: str) -> tuple[str, str]:
    """A planning matter as a highlight: the statement, then the reason."""
    statement, detail = document_analysis.split_note(text)
    if detail or not statement:
        return statement, detail
    parts = _CLAUSE_END.split(statement, maxsplit=1)
    if len(parts) == 1:
        return statement, ""
    return f"{parts[0]}.", parts[1][:1].upper() + parts[1][1:]


def _category_breakdown(documents: list[dict]) -> str:
    """"2 policy documents and 2 sets of minutes", from the categories present."""
    labels = {
        "policy": ("policy document", "policy documents"),
        "regulation": ("regulation", "regulations"),
        "contract": ("contract", "contracts"),
        "minutes": ("set of minutes", "sets of minutes"),
        "prior_report": ("prior report", "prior reports"),
        "background": ("background document", "background documents"),
    }
    counts: dict[str, int] = {}
    for item in documents:
        category = str(item.get("category") or "")
        counts[category] = counts.get(category, 0) + 1
    parts = [
        f"{total} {labels[category][0 if total == 1 else 1]}"
        for category, total in sorted(
            counts.items(), key=lambda pair: _PLANNING_CATEGORY_RANK.get(pair[0], 9)
        )
        if category in labels
    ]
    if not parts:
        return ""
    if len(parts) == 1:
        return parts[0]
    return f"{', '.join(parts[:-1])} and {parts[-1]}"


def _assessment_sentence(impact: str, document_ids: list[str]) -> str:
    """What the assessment concluded, said once, in the auditor's terms."""

    subject = counted(len(document_ids), "document")
    return {
        "none": f"I read {subject} and the plan already accounts for it — nothing to change.",
        "apm": f"I read {subject}: the memorandum needs revising, the matrix does not.",
        "rcm": f"I read {subject}: the matrix needs revising, the memorandum does not.",
        "both": f"I read {subject}: both the memorandum and the matrix need revising.",
    }.get(impact, f"I assessed what {subject} changes.")


class AuditWorkflowExecution(ActionExecution):
    """Per-unit audit execution bindings and projections for the scheduler."""

    def __init__(
        self,
        workspace: Workspace,
        run: dict,
        handle,
        *,
        runtime: RunRuntime | None = None,
        context_resolver: ContextResolver | None = None,
    ):
        """Create the audit execution adapter with an injectable per-run runtime.

        The optional dependencies preserve the existing three-argument
        construction API while letting a caller supply its own runtime or context
        resolver.
        """
        super().__init__(workspace, run, handle, runtime=runtime)
        self.context_resolver = context_resolver or ContextResolver()
        self.scheduler: WorkflowRunner | None = None
        self._test_generate_shared_lock = threading.Lock()
        self._test_generate_shared_cache: tuple[tuple[str, ...] | None, dict[str, object]] | None = None

    def _clear_stage_caches(self) -> None:
        with self._test_generate_shared_lock:
            self._test_generate_shared_cache = None

    def _test_generate_shared(self, document_ids: list[str] | None) -> dict[str, object]:
        key = tuple(document_ids) if document_ids is not None else None
        with self._test_generate_shared_lock:
            if self._test_generate_shared_cache is not None and self._test_generate_shared_cache[0] == key:
                return self._test_generate_shared_cache[1]
            shared = test_generate_shared_candidates(self.ws, document_ids=document_ids)
            self._test_generate_shared_cache = (key, shared)
            return shared

    # ------------------------------------------------------------ ledger
    def _refresh_dynamic_limits(self) -> None:
        with doc_tests.request_cache_scope():
            self._refresh_dynamic_limits_in_scope()

    def _refresh_dynamic_limits_in_scope(self) -> None:
        stored = doc_tests.stored_tests(self.ws)
        test_count = len(self.ws.data_tests) + len(stored)
        qa_pairs = assessment_pairs(stored)
        eligible_findings = sum(
            item.get("outcome") == "exception"
            for item in self.ws.observations
        )
        calculated = (
            20 + 4 * len(self.ws.rcm) + 4 * test_count
            + 2 * qa_pairs + 2 * eligible_findings
            # One consolidation turn once there are two drafts to compare.
            + (1 if eligible_findings >= 2 or len(self.ws.findings) >= 2 else 0)
            + report.DRAFTING_TURNS
        )
        document_scope = dict(
            (self.run.get("workflow") or {}).get("scope") or {}
        )
        resolved_documents = resolve_document_scope(
            self.ws, document_scope
        )
        document_specs = [
            spec
            for document_id in resolved_documents.document_ids
            for spec in analysis_unit_specs(
                self.ws, document_id, document_scope
            )
        ]
        text_units = sum(
            spec["kind"] == "document_chunk_analysis"
            for spec in document_specs
        )
        visual_units = sum(
            spec["kind"] == "document_visual_page_analysis"
            and not spec.get("unsupported_reason")
            for spec in document_specs
        )
        corpus_documents = corpus_scope(self.ws, document_scope)
        allowed_transcriptions, _ = transcription_plan(
            self.ws, corpus_documents.document_ids, document_scope
        )
        transcription_units = sum(
            not item["has_transcript"] for item in allowed_transcriptions
        )
        image_units = visual_units + transcription_units
        # Group merges are planned only once the chunk maps have settled
        # (``DocumentWorkflowExecution._prepare_group_merge_plan`` writes the
        # plan into this run's scope at the start of that stage), so they are
        # counted here on the refresh that follows, as the standalone
        # documents runner already does. Each is one turn over a full
        # merge-sized prompt.
        planned_groups = sum(
            len(groups)
            for groups in (
                document_scope.get("document_analysis_groups") or {}
            ).values()
        )
        document_turns = (
            len(document_specs)
            + transcription_units * 2
            + planned_groups
            + max(1, len(resolved_documents.document_ids))
        )
        calculated += document_turns
        prompt_allowance = (
            calculated * 10_000
            + text_units * 2_000
            + visual_units * 10_480
            + transcription_units * 20_480
            + planned_groups * 5_000
        )
        self.update_limits(
            {
                "max_model_turns": calculated,
                "max_estimated_prompt_tokens": prompt_allowance,
                "max_completion_tokens": calculated * 4_000
                + section_note_completion_allowance(text_units),
                "max_image_parts": max(4, image_units * 4),
                "max_prepared_image_bytes": max(
                    12 * 1024 * 1024,
                    image_units * 12 * 1024 * 1024,
                ),
                "max_prepared_image_pixels": max(
                    12_000_000, image_units * 12_000_000
                ),
                # ``fieldwork.executed`` fans out one unit per assessment, and
                # large scanned PDFs can fan out one transcription unit per
                # page, so raise the stage's unit ceiling alongside its turns.
                "max_units_per_stage": max(
                    qa_pairs + DOC_TEST_UNIT_HEADROOM,
                    len(document_specs) + 2,
                    transcription_units + 2,
                ),
            },
            grow_only=True,
        )

    def milestone_projection(
        self,
        subject: Workspace,
        run: dict,
        capability: workflow.Capability,
        stage: dict,
    ) -> dict | None:
        """Build compact audit-deliverable summaries from durable local state."""
        self.ws = subject
        capability_id = capability.id
        if capability_id in UNNARRATED_CAPABILITIES:
            return None
        units = list(stage.get("units") or [])
        done = sum(unit.get("status") in {"succeeded", "skipped"} for unit in units)
        attention = sum(
            unit.get("status")
            in {
                "failed",
                "conflict",
                "blocked",
                "awaiting_input",
                "awaiting_confirmation",
            }
            for unit in units
        )
        refs = list(dict.fromkeys(
            ref for unit in units for ref in unit.get("result_refs") or []
        ))
        state = "completed_with_issues" if attention else "completed"
        changes = run.get("planning_changes") or {}

        if capability_id == "planning.apm_ready":
            updated = int(changes.get("apm_updated") or 0)
            proposed = int(changes.get("apm_proposed") or 0)
            # Read the memorandum, not only the material it was drafted from.
            # This row's artifact is the APM; summarising the governing
            # documents' analysis put another stage's notes about the client's
            # own minutes under a headline saying the memorandum is ready, where
            # they read as a defect in the memorandum. Those notes belong to the
            # document-analysis milestone, which now counts them.
            markdown = str((subject.planning or {}).get("apm_markdown") or "")
            governing = _planning_documents(subject)
            risks = planning_workers.planned_risk_themes(markdown)
            argued = planning_workers.unstructured_risk_sections(markdown)
            matters = planning_workers.planning_matters(markdown)
            basis = _category_breakdown(governing)
            summary = (
                f"Plans the engagement from {basis}"
                if basis
                else "Plans the engagement with no governing documents to work from"
            )
            if risks:
                summary += (
                    f", and sets a planned response against "
                    f"{counted(len(risks), 'risk')}."
                )
                if argued:
                    # Reported per section rather than per memorandum. A memo
                    # that enumerates in one risk section and argues in prose in
                    # another is the case this row used to call healthy: the
                    # count came from whichever section did enumerate, and the
                    # one that did not was never mentioned. That is how a cycle
                    # was designed against three fraud themes while the seven
                    # key risks beneath them reached nothing.
                    summary += (
                        f" {_quoted_headings(argued)} is argued as prose and "
                        f"enumerates none of them, so the themes the cycle and "
                        f"the matrix are built from omit that section."
                    )
            elif argued:
                # Prose is a legitimate way to argue a risk assessment. It is
                # also the shape the RCM cannot build rows from, so a reader
                # deciding whether to run the matrix needs to know now.
                summary += (
                    f". Its risk assessment is argued as prose under "
                    f"{_quoted_headings(argued)}, so it enumerates no risk for "
                    "the matrix to build from."
                )
            else:
                summary += " and enumerates no risk."
            summary += " " + _matters_sentence(matters)
            # A memorandum that assesses no risk at all is not a plan anyone can
            # work from, whatever else it covers.
            thin = not risks and not argued
            # Nor is one whose risk assessment only partly reaches the matrix:
            # the count looks healthy, and everything built downstream from the
            # themes is silently working from a subset of the plan.
            partial = bool(risks and argued)
            metrics = [
                {"label": "Risks assessed", "value": len(risks)},
                {"label": "Governing documents", "value": len(governing)},
                {"label": "Updated", "value": updated},
                {"label": "Proposed for approval", "value": proposed},
            ]
            # Omitted rather than reported as zero on a memorandum that has no
            # section for matters: "0" is an answer this one never gave.
            if matters is not None:
                metrics.insert(1, {"label": "Matters to confirm", "value": len(matters)})
            headline = "Audit planning memorandum ready"
            if thin:
                headline += " — no risk assessed"
            elif partial:
                headline += " — part of the risk assessment enumerates nothing"
            return {
                "status": (
                    "completed_with_issues" if thin or partial else state
                ),
                "headline": headline,
                "summary": summary,
                "metrics": metrics,
                # What the memorandum itself says it could not settle. Same
                # shape as any other highlight — a statement to scan and the
                # reason under it — but sourced from the artifact on this row.
                # A risk section that enumerated nothing leads, because unlike
                # the matters it is not something the memorandum knows it owes.
                "highlights": ([
                    {
                        "severity": "warning",
                        "label": (
                            f"{_quoted_headings(argued)} enumerates no risk "
                            "theme"
                        ),
                        "detail": (
                            "Its risks are argued as prose, so they are not "
                            "among the themes the cycle design and the matrix "
                            "are built from. Name each risk as a sub-heading "
                            "or a bold-led item to bring the section in."
                        ),
                        "artifact_ref": "planning:apm",
                    }
                ] if partial else []) + [
                    # A matter to confirm is part of the plan, not a defect in
                    # it: the memorandum names it so fieldwork can settle it.
                    # Graded "info" so the record does not count it as a flag.
                    {
                        "severity": "info",
                        "label": statement,
                        "detail": detail,
                        "artifact_ref": "planning:apm",
                    }
                    for statement, detail in (
                        _split_note(item) for item in (matters or [])
                    )
                    if statement
                ][:HIGHLIGHT_LIMIT],
                "artifact_refs": refs or ["planning:apm"],
            }
        if capability_id == "planning.rcm_ready":
            # A matrix is a distribution before it is a list. Reading it as
            # "one critical, eight high" is what an auditor does first, and
            # three rows quoted at equal weight — which is what a milestone
            # built only from highlights can say — buried that.
            rows = list(subject.rcm)
            incomplete = [row for row in rows if _incomplete(row)]
            by_rating: dict[str, list[dict]] = {}
            for row in rows:
                by_rating.setdefault(_rating(row), []).append(row)
            critical = by_rating.get("critical", [])
            high = by_rating.get("high", [])
            processes = _processes(rows)
            return {
                "status": "completed_with_issues" if incomplete or attention else state,
                "headline": (
                    f"Risk and control matrix drafted — "
                    f"{counted(len(incomplete), 'row')} incomplete"
                    if incomplete else "Risk and control matrix ready"
                ),
                # The counts moved to the tally, so the sentence says what the
                # matrix covers instead of repeating them.
                "summary": (
                    f"{counted(len(rows), 'row')} covering "
                    f"{counted(len(processes), 'process', 'processes')}, each "
                    "pairing a risk with the control the entity relies on."
                    + (
                        f" {counted(len(incomplete), 'row')} "
                        f"{verb(len(incomplete), 'is', 'are')} missing a risk or "
                        "control description and cannot support coverage."
                        if incomplete else ""
                    )
                ),
                "metrics": [
                    {"label": "RCM rows", "value": len(rows)},
                    {"label": "Created", "value": int(changes.get("rcm_created") or 0)},
                    {"label": "Updated", "value": int(changes.get("rcm_updated") or 0)},
                    {"label": "Preserved", "value": int(changes.get("rcm_preserved") or 0)},
                    {"label": "High or critical", "value": len(critical) + len(high)},
                ],
                "stats": _rating_tally(by_rating, incomplete),
                "highlights": _rcm_highlights(critical, high, incomplete),
                "artifact_refs": refs,
            }
        if capability_id == "tests.specified":
            doc_count = len(doc_tests.list_tests(subject))
            total = len(subject.data_tests) + doc_count
            uncovered = sum(not (row.get("test_refs") or []) for row in subject.rcm)
            return {
                "status": "completed_with_issues" if uncovered or attention else state,
                "headline": (
                    f"Tests specified — {counted(uncovered, 'risk')} still uncovered"
                    if uncovered else "Tests specified"
                ),
                "summary": (
                    f"Prepared {counted(total, 'test')}: "
                    f"{counted(len(subject.data_tests), 'data test')} and "
                    f"{counted(doc_count, 'document test')}."
                    + (
                        f" {counted(uncovered, 'RCM row')} still "
                        f"{verb(uncovered, 'has', 'have')} no linked test."
                        if uncovered else ""
                    )
                ),
                "metrics": [
                    {"label": "Tests", "value": total},
                    {"label": "Created", "value": int(changes.get("test_created") or 0)},
                    {"label": "Updated", "value": int(changes.get("test_updated") or 0)},
                    {"label": "Preserved", "value": int(changes.get("test_preserved") or 0)},
                    {"label": "Retired", "value": int(changes.get("test_retired") or 0)},
                    {"label": "RCM rows without tests", "value": uncovered},
                ],
                # A risk nobody can test is the fact worth carrying out of this
                # stage; the tests that were built speak for themselves.
                "highlights": [
                    {
                        "severity": "warning",
                        "label": _rcm_label(row),
                        "detail": "No test covers this row, so it cannot pass coverage.",
                        "artifact_ref": f"rcm:{row.get('id')}",
                    }
                    for row in sorted(
                        (item for item in subject.rcm if not (item.get("test_refs") or [])),
                        key=lambda item: (
                            _SEVERITY_RANK.get(
                                str(item.get("risk_rating") or "").casefold(), 9
                            ),
                            str(item.get("id") or ""),
                        ),
                    )
                ][:HIGHLIGHT_LIMIT],
                "artifact_refs": refs,
            }
        if capability_id == "fieldwork.executed":
            return {
                "status": state,
                # Titled by outcome, not by stage lifecycle. "Complete" here only
                # ever meant "the stage stopped running", so a card reading
                # "Fieldwork execution complete" sat directly above a body saying
                # 0 of 2 completed and 2 failed.
                "headline": (
                    f"Fieldwork ran — {counted(attention, 'test')} "
                    f"{verb(attention)} you"
                    if attention else "Fieldwork complete"
                ),
                "summary": (
                    f"Completed {done} of {counted(len(units), 'scheduled test')}. "
                    f"{counted(attention, 'test')} failed or "
                    f"{verb(attention)} your attention."
                    if attention else
                    f"Completed all {counted(len(units), 'scheduled test')}."
                ),
                "metrics": [
                    {"label": "Scheduled", "value": len(units)},
                    {"label": "Completed", "value": done},
                    {"label": "Needs attention", "value": attention},
                    {
                        "label": "Open evidence requests",
                        "value": sum(
                            item.get("status") in {"open", "requested"}
                            for item in subject.evidence_requests
                        ),
                    },
                ],
                # Which tests stopped, and why. A count of failures tells an
                # auditor to go looking; the titles tell them where.
                "highlights": [
                    {
                        "severity": (
                            "error" if unit.get("status") in {"failed", "conflict"}
                            else "warning"
                        ),
                        "label": narration.subject_of(unit)
                        or str(unit.get("title") or "Scheduled test"),
                        "detail": narration.humanize(unit.get("error_code"))
                        or str(unit.get("error") or "").strip()
                        or f"Stopped as {narration.humanize(unit.get('status'))}.",
                        "artifact_ref": next(
                            iter(unit.get("result_refs") or []), ""
                        ),
                    }
                    for unit in units
                    if unit.get("status") in {
                        "failed", "conflict", "blocked",
                        "awaiting_input", "awaiting_confirmation",
                    }
                ][:HIGHLIGHT_LIMIT],
                "artifact_refs": refs,
            }
        if capability_id == "results.rolled_up":
            rows = [
                row.get("execution_rollup") or {}
                for row in subject.rcm
            ]
            exceptions = sum(int(row.get("exceptions") or 0) for row in rows)
            exception_observations = sum(
                item.get("outcome") == "exception" for item in subject.observations
            )
            gap_ids = {
                str(item.get("id")) for item in subject.observations
                if item.get("classification") == rcm_execution.CONTROL_GAP_CLASSIFICATION
            }
            covers = [
                str(item.get("covered_by"))
                for item in subject.observations
                if item.get("outcome") == "exception" and item.get("covered_by")
            ]
            # A row's test exceptions folded into its missing-control finding
            # are not duplicates: they are the risk occurring with nothing
            # controlling it, and that finding says so.
            folded = sum(cover in gap_ids for cover in covers)
            covered = len(covers) - folded
            return {
                # Exceptions are what the roll-up concludes, not a fault in it:
                # a matrix with ineffective controls is a finished roll-up, and
                # its tally and highlights already say where they landed. Marked
                # as an issue, it drew the conclusions row amber on every
                # engagement that found anything.
                "status": state,
                "headline": "Results and observations updated",
                "summary": (
                    f"Rolled results into {counted(len(rows), 'RCM row')}. "
                    f"Recorded {counted(exceptions, 'exception')} across "
                    f"{counted(exception_observations, 'exception observation')}."
                    + (
                        f" {counted(covered, 'observation')} "
                        f"{verb(covered, 'is', 'are')} covered by a duplicate "
                        "test on the same row and will not be drafted separately."
                        if covered else ""
                    )
                    + (
                        f" {counted(folded, 'observation')} on rows with no control "
                        f"{verb(folded, 'is', 'are')} folded into the finding on the "
                        "missing control."
                        if folded else ""
                    )
                ),
                "metrics": [
                    {"label": "RCM rows", "value": len(rows)},
                    {"label": "Exceptions", "value": exceptions},
                    {"label": "Exception observations", "value": exception_observations},
                    *(
                        [{"label": "Covered by a duplicate test", "value": covered}]
                        if covered else []
                    ),
                    *(
                        [{"label": "Folded into a missing-control finding", "value": folded}]
                        if folded else []
                    ),
                ],
                "stats": _conclusion_tally(rows),
                # Where the exceptions landed, worst first — the question an
                # auditor asks the moment fieldwork stops.
                "highlights": [
                    {
                        "severity": (
                            "error"
                            if str((row.get("execution_rollup") or {}).get("control_conclusion") or "")
                            == "ineffective"
                            else "warning"
                        ),
                        "label": _rcm_label(row),
                        "detail": (
                            f"{counted(int((row.get('execution_rollup') or {}).get('exceptions') or 0), 'exception')}"
                            f" across "
                            f"{counted(int((row.get('execution_rollup') or {}).get('completed') or 0), 'completed test')}"
                            + (
                                " — control concluded ineffective."
                                if str((row.get("execution_rollup") or {}).get("control_conclusion") or "")
                                == "ineffective"
                                else "."
                            )
                        ),
                        "artifact_ref": f"rcm:{row.get('id')}",
                    }
                    for row in sorted(
                        (
                            item for item in subject.rcm
                            if int((item.get("execution_rollup") or {}).get("exceptions") or 0)
                        ),
                        key=lambda item: (
                            -int((item.get("execution_rollup") or {}).get("exceptions") or 0),
                            str(item.get("id") or ""),
                        ),
                    )
                ][:HIGHLIGHT_LIMIT],
                "artifact_refs": refs,
            }
        if capability_id == "findings.consolidated":
            basis = finding_consolidation.basis_sha1(subject)
            suggestion = finding_consolidation.load(subject, basis) or {}
            groups = list(suggestion.get("groups") or [])
            undecided = finding_consolidation.undecided_groups(suggestion)
            accepted = [group for group in groups if group.get("decision") == "accepted"]
            entity_backed = sum(group.get("basis") == "entity" for group in groups)
            process_only = len(groups) - entity_backed
            merged = sum(len(group.get("observation_ids") or []) - 1 for group in accepted)
            return {
                "status": "needs_review" if undecided else state,
                "headline": "Consolidation review",
                "summary": (
                    (
                        f"Suggested {counted(len(groups), 'consolidation')}: "
                        f"{entity_backed} backed by shared records, {process_only} by a "
                        f"shared process. {counted(len(accepted), 'group')} "
                        f"{verb(len(accepted), 'is', 'are')} drafted as one finding each"
                        + (
                            f", saving {counted(merged, 'draft')}"
                            if merged
                            else ""
                        )
                        + "."
                        + (
                            f" {counted(len(undecided), 'suggestion')} "
                            f"{verb(len(undecided), 'awaits', 'await')} a decision on the "
                            "Findings page; until then its observations are drafted separately."
                            if undecided
                            else ""
                        )
                    )
                    if groups
                    else "Reviewed the exceptions for consolidation; each stands on its own."
                ),
                "metrics": [
                    {"label": "Groups suggested", "value": len(groups)},
                    {"label": "Accepted", "value": len(accepted)},
                    {"label": "Entity-backed", "value": entity_backed},
                    {"label": "Process-only", "value": process_only},
                    {"label": "Undecided", "value": len(undecided)},
                ],
                "highlights": [
                    {
                        "severity": "warning",
                        "label": str(group.get("proposed_title") or group.get("group_id") or ""),
                        "detail": (
                            f"{counted(len(group.get('observation_ids') or []), 'observation')}, "
                            f"{narration.humanize(str(group.get('relation') or ''))}. "
                            + str(group.get("rationale") or "")
                        ),
                        "artifact_ref": f"observation:{group.get('lead_observation_id') or ''}",
                    }
                    for group in undecided
                ][:HIGHLIGHT_LIMIT],
                "artifact_refs": refs,
            }
        if capability_id == "findings.drafted":
            findings = [
                item for item in subject.findings
                if item.get("agent_run_id") == run.get("id")
            ]
            by_severity: dict[str, int] = {}
            for item in findings:
                severity = str(item.get("severity") or "unspecified")
                by_severity[severity] = by_severity.get(severity, 0) + 1
            distribution = ", ".join(
                f"{count} {severity}" for severity, count in sorted(by_severity.items())
            ) or "no new drafts"
            return {
                "status": state,
                "headline": "Finding drafts prepared",
                "summary": (
                    f"Prepared {counted(len(findings), 'evidence-linked finding draft')} "
                    f"({distribution})."
                    + (
                        f" {counted(attention, 'item')} {verb(attention)} attention."
                        if attention else ""
                    )
                ),
                "metrics": [
                    {"label": "Drafts prepared", "value": len(findings)},
                    {"label": "Needs attention", "value": attention},
                ],
                # The most material drafts, named. A severity distribution says
                # how many; only the titles say what.
                "highlights": [
                    {
                        "severity": (
                            "error"
                            if str(item.get("severity") or "").casefold()
                            in {"critical", "high"}
                            else "warning"
                        ),
                        "label": str(item.get("title") or "Untitled finding"),
                        "detail": _lead_sentence(
                            str(item.get("narrative") or ""), section="Condition"
                        ) or f"{str(item.get('severity') or 'unspecified').capitalize()} severity.",
                        "artifact_ref": f"finding:{item.get('id')}",
                    }
                    for item in sorted(
                        findings,
                        key=lambda item: (
                            _SEVERITY_RANK.get(
                                str(item.get("severity") or "").casefold(), 9
                            ),
                            str(item.get("id") or ""),
                        ),
                    )
                ][:HIGHLIGHT_LIMIT],
                "artifact_refs": refs,
            }
        if capability_id == "working_papers.generated":
            return {
                "status": state,
                "headline": "RCM working papers generated",
                "summary": (
                    f"Generated {done} of "
                    f"{counted(len(units), 'scheduled working paper')}."
                    + (
                        f" {counted(attention, 'paper')} could not be completed."
                        if attention else ""
                    )
                ),
                "metrics": [
                    {"label": "Generated", "value": done},
                    {"label": "Needs attention", "value": attention},
                ],
                "artifact_refs": refs,
            }
        if capability_id == "report.working_draft":
            reconciliation = any(
                unit.get("status") == "awaiting_confirmation" for unit in units
            )
            supported = sum(
                bool(item.get("auditor_confirmed"))
                for item in subject.findings
            )
            return {
                "status": "needs_review" if reconciliation else state,
                "headline": "Report working draft ready",
                "summary": (
                    "Prepared the report working draft using "
                    + counted(supported, "auditor-confirmed finding")
                    + ". "
                    + (
                        "An auditor-edited draft was preserved and needs reconciliation."
                        if reconciliation
                        else "No draft reconciliation is pending."
                    )
                ),
                "metrics": [
                    {"label": "Confirmed findings represented", "value": supported},
                    {"label": "Reconciliation required", "value": reconciliation},
                ],
                "artifact_refs": refs or ["report:draft"],
            }
        if capability_id == "audit.verified":
            outcome = run.get("audit_outcome") or {}
            output_gate_count = len(output_issues(outcome)) if outcome else 0
            return {
                "status": "completed" if outcome.get("audit_complete") else "needs_review",
                "headline": (
                    "Audit verification complete"
                    if outcome.get("audit_complete")
                    else "Audit verification found open items"
                ),
                "summary": (
                    f"Completion status: {outcome.get('completion_status') or 'unknown'}. "
                    f"Report quality errors: "
                    f"{outcome.get('report_quality_errors') or 0}; "
                    f"open output gates: {output_gate_count}."
                ),
                "metrics": [
                    {"label": "Audit complete", "value": bool(outcome.get("audit_complete"))},
                    {
                        "label": "Report quality errors",
                        "value": int(outcome.get("report_quality_errors") or 0),
                    },
                    {"label": "Open output gates", "value": output_gate_count},
                ],
                "artifact_refs": refs or [VERIFICATION_REF],
            }
        return None

    def _curated_document_ids(self) -> list[str] | None:
        """The auditor's explicit planning-document curation, if any.

        Curation lives on the run, not in a derived snapshot: when the auditor
        named documents, every model-backed planning capability is restricted to
        exactly those. Otherwise each capability's declared bounded selector
        decides which documents are relevant.
        """
        curated = [
            str(value).strip()
            for value in (self.context.get("document_ids") or [])
            if str(value).strip()
        ]
        return curated or None

    def _bind_planning_context(
        self,
        subject: Workspace,
        run: dict,
        capability: workflow.Capability,
        stage: dict,
        unit: dict,
    ) -> BoundUnitPipeline | DeterministicUnitResult:
        """Bind planning-context synthesis to the shared ``UnitPipeline``.

        Synthesis reads only the declared context — the current planning context
        and bounded material from the selected documents — and the registered
        ``planning.context`` executor merges the accepted fields under the
        planning-context parent guard, preserving auditor-entered fields.

        When no document supplies usable material there is nothing to synthesize
        from, so the unit settles without a model call and the existing context
        stands. Producing durable document analyses is the documents subsystem's
        own capability, not a side effect of planning.
        """
        self.ws = subject
        document_ids = self._curated_document_ids()
        scope = planning_context_scope(
            self.ws,
            document_ids=document_ids,
            instruction=workflow_scope(self.run).get("instruction"),
        )
        supplied = scope.candidates.get("planning_documents") or ()
        task = self.add_task(
            "context",
            "planning:context",
            "Assemble planning context",
            "Reviewing workspace data and available documents…",
        )
        if not supplied:
            self.warn(
                "No document material is available to synthesize planning context; "
                "the current context stands."
            )
            self.task_status(task, "completed")
            return DeterministicUnitResult("succeeded", ("planning:context",))
        expected_context = parent_hashes(self.ws, ["planning:context"])
        target = PlanningContextExecutorTarget(self.ws, self.run["id"])
        self.task_detail(
            task,
            f"Synthesizing planning context from {len(supplied)} "
            f"document{'s' if len(supplied) != 1 else ''}…",
        )

        def context_provider():
            return resolve_context(self, self.context_resolver, capability, unit, scope)

        def approval_provider(proposal):
            accepted = self.request_approval(
                "context",
                task,
                [
                    self.proposal_item(
                        "Planning context from imported documents",
                        "Grounded facts extracted from the selected engagement "
                        "material.",
                        {"context": dict(proposal.get("context") or {})},
                        {"document_ids": list(document_ids or [])},
                    )
                ],
            )
            return {"context": dict(accepted[0]["spec"]["context"])} if accepted else None

        def on_committed(_stage, _unit, outcome) -> None:
            self.ws = target.workspace
            if outcome.receipt is not None and dict(outcome.receipt.output).get(
                "recovered_from_labelled_facts"
            ):
                self.warn(
                    "Planning-context synthesis returned no usable fields; "
                    "recovered labelled facts from the supplied documents."
                )
            self.record_artifact(
                "planning", "context", "planning:context", "updated", task
            )
            self.task_status(task, "completed")

        return BoundUnitPipeline(
            request=UnitPipelineRequest(
                capability_id=capability.id,
                unit_id=unit["id"],
                worker_id="planning.context",
                executor_id="planning.context",
                unit_input={
                    "kind": unit.get("kind"),
                    "input_sha1": unit.get("input_sha1"),
                    "parent_refs": list(unit.get("parent_refs") or []),
                },
                activity={
                    "artifact_refs": ["planning:context"],
                    "task_id": task["id"],
                },
                expected_revision=self.ws.revision,
                expected_parents=expected_context,
                capability_definition_hash=workflow.capability_definition_hash(capability),
                approval_kind=(
                    "context" if self.run["mode"] == "permission" else None
                ),
                proposal_reference=unit.get("proposal_sidecar"),
                receipt_reference=unit.get("receipt_sidecar"),
            ),
            context_provider=context_provider,
            context_identity_provider=lambda manifest: self.context_resolver.execution_identity(
                capability, manifest
            ),
            target=target,
            approval_provider=(
                approval_provider if self.run["mode"] == "permission" else None
            ),
            # Deliberately not a post-commit postcondition: a committed
            # synthesis is a real outcome even when the available sources do
            # not establish every planning detail.
            readiness_provider=None,
            on_committed=on_committed,
        )

    def _bind_apm(
        self,
        subject: Workspace,
        run: dict,
        capability: workflow.Capability,
        stage: dict,
        unit: dict,
    ) -> BoundUnitPipeline:
        """Bind the APM capability to the shared ``UnitPipeline``.

        This is the native pipeline binding for ``planning.apm_ready``: the
        domain-neutral :class:`WorkflowRunner` owns manifest/proposal/receipt
        persistence, proposal reuse, approval, and readiness reevaluation. The
        binding supplies only the APM-specific context, executor target, and two
        domain callbacks — post-commit bookkeeping and the auditor-edit-preserved
        conflict translation — that the scheduler invokes.
        """
        self.ws = subject
        expected_context = parent_hashes(self.ws, ["planning:context"])
        target = ApmExecutorTarget(
            self.ws,
            self.run["id"],
            allow_auditor_overwrite=self.run["mode"] == "permission",
        )
        task = self.add_task("apm", "workflow:apm", "Audit planning memorandum")

        def context_provider():
            return resolve_context(
                self,
                self.context_resolver,
                capability,
                unit,
                apm_document_methodology_scope(
                    self.ws,
                    document_ids=self._curated_document_ids(),
                    instruction=workflow_scope(self.run).get("instruction"),
                ),
            )

        def approval_provider(proposal):
            proposals = [
                self.proposal_item(
                    "Audit planning memorandum",
                    "Drafted from the current planning basis.",
                    dict(proposal),
                )
            ]
            accepted = self.request_approval("apm", task, proposals)
            return dict(accepted[0]["spec"]) if accepted else None

        def on_committed(_stage, _unit, _outcome) -> None:
            self.ws = target.workspace
            self.run["planning_changes"]["apm_updated"] += 1
            self.record_artifact("planning", "apm", "planning:apm", "updated", task)

        def conflict_handler(_stage, _unit, error) -> tuple[str, str] | None:
            if str(error) != AUDITOR_EDIT_PRESERVED:
                return None
            self.run.setdefault("planning_revisions", []).append(
                {
                    "kind": "apm",
                    "status": "proposed",
                    "sidecar": dict(error.proposal_reference or {}),
                }
            )
            self.run["planning_changes"]["apm_proposed"] += 1
            return ("awaiting_confirmation", "Auditor-owned APM was preserved.")

        return BoundUnitPipeline(
            request=UnitPipelineRequest(
                capability_id=capability.id,
                unit_id=unit["id"],
                worker_id="planning.apm",
                executor_id="planning.apm",
                unit_input={
                    "kind": unit.get("kind"),
                    "input_sha1": unit.get("input_sha1"),
                    "parent_refs": list(unit.get("parent_refs") or []),
                },
                activity={
                    "artifact_refs": ["planning:apm"],
                    "task_id": task["id"],
                },
                expected_revision=self.ws.revision,
                expected_parents=expected_context,
                capability_definition_hash=workflow.capability_definition_hash(capability),
                approval_kind=("apm" if self.run["mode"] == "permission" else None),
                proposal_reference=unit.get("proposal_sidecar"),
                receipt_reference=unit.get("receipt_sidecar"),
            ),
            context_provider=context_provider,
            context_identity_provider=lambda manifest: self.context_resolver.execution_identity(
                capability, manifest
            ),
            target=target,
            approval_provider=(
                approval_provider if self.run["mode"] == "permission" else None
            ),
            readiness_provider=lambda: capability.readiness(target.workspace, {}),
            on_committed=on_committed,
            conflict_handler=conflict_handler,
        )

    def _bind_delta_review(
        self,
        subject: Workspace,
        run: dict,
        capability: workflow.Capability,
        stage: dict,
        unit: dict,
    ) -> BoundUnitPipeline:
        """Bind the change assessment to the shared ``UnitPipeline``.

        The one unit in the audit workflow that commits nothing. It still runs
        the whole pipeline — declared context, one worker turn, a persisted
        proposal, approval in permission mode, a guarded write, a receipt —
        because an assessment an auditor will act on has to be as reviewable as
        the revision it triggers.
        """

        self.ws = subject
        document_ids = [
            str(value)
            for value in ((unit.get("input_payload") or {}).get("document_ids") or [])
        ] or [
            ref.split(":", 1)[1]
            for ref in unit.get("parent_refs") or []
            if str(ref).startswith("document:")
        ]
        basis = str(
            (unit.get("input_payload") or {}).get("basis_sha1")
            or planning_delta.basis_sha1(self.ws, document_ids)
        )
        expected_context = parent_hashes(self.ws, [APM_ARTIFACT_REF])
        target = DeltaExecutorTarget(
            self.ws,
            self.run["id"],
            document_ids=tuple(document_ids),
            basis_sha1=basis,
        )
        task = self.add_task(
            "change_assessment", "workflow:change_assessment", "Change assessment"
        )

        def context_provider():
            return resolve_context(
                self,
                self.context_resolver,
                capability,
                unit,
                delta_review_scope(
                    self.ws,
                    document_ids=document_ids,
                    instruction=workflow_scope(self.run).get("instruction"),
                ),
            )

        def approval_provider(proposal):
            proposals = [
                self.proposal_item(
                    "Change assessment",
                    str(proposal.get("summary") or "What the new evidence changes."),
                    dict(proposal),
                )
            ]
            accepted = self.request_approval("change_assessment", task, proposals)
            return dict(accepted[0]["spec"]) if accepted else None

        def on_committed(_stage, _unit, outcome) -> None:
            self.ws = target.workspace
            impact = str((getattr(outcome, "output", None) or {}).get("impact") or "")
            narration.say(
                self.run,
                self.emit,
                _assessment_sentence(impact, document_ids),
            )

        return BoundUnitPipeline(
            request=UnitPipelineRequest(
                capability_id=capability.id,
                unit_id=unit["id"],
                worker_id="planning.delta_review",
                executor_id="planning.delta",
                unit_input={
                    "kind": unit.get("kind"),
                    "input_sha1": unit.get("input_sha1"),
                    "parent_refs": list(unit.get("parent_refs") or []),
                    "document_ids": document_ids,
                    "basis_sha1": basis,
                },
                activity={
                    "artifact_refs": [f"document:{value}" for value in document_ids],
                    "task_id": task["id"],
                },
                expected_revision=self.ws.revision,
                expected_parents=expected_context,
                capability_definition_hash=workflow.capability_definition_hash(capability),
                approval_kind=(
                    "change_assessment" if self.run["mode"] == "permission" else None
                ),
                proposal_reference=unit.get("proposal_sidecar"),
                receipt_reference=unit.get("receipt_sidecar"),
            ),
            context_provider=context_provider,
            context_identity_provider=lambda manifest: self.context_resolver.execution_identity(
                capability, manifest
            ),
            target=target,
            approval_provider=(
                approval_provider if self.run["mode"] == "permission" else None
            ),
            readiness_provider=lambda: capability.readiness(
                target.workspace, workflow_scope(self.run)
            ),
            on_committed=on_committed,
        )

    def _revision_brief(
        self, instruction: str, assessment: str, kind: str, matrix: str | None = None
    ) -> str:
        """The instruction a revision worker reads: the auditor's words, then
        the change assessment it was asked to apply, if any — for a matrix
        revision, the changes the assessment asks of that matrix."""

        parts = [instruction] if instruction else []
        if assessment:
            rendered = planning_revision.assessment_instruction(
                self.ws, assessment, kind, matrix
            )
            if rendered:
                parts.append(rendered)
        return "\n\n".join(parts)

    def _bind_rcm_revision(
        self,
        subject: Workspace,
        run: dict,
        capability: workflow.Capability,
        stage: dict,
        unit: dict,
    ) -> BoundUnitPipeline:
        """Bind a requested matrix revision to the shared ``UnitPipeline``.

        One unit over every row in scope. The row hashes join the memorandum's
        as guarded parents, so a row edited while the turn ran conflicts the
        commit instead of being overwritten by a decision made about its old
        wording.
        """

        self.ws = subject
        scope = workflow_scope(self.run)
        instruction, assessment, request = planning_capabilities.revision_request(scope, "rcm")
        # One matrix's rows (framework 4f): the default's unit is
        # ``rcm_revision``, another's ``rcm_revision.<MTX-id>``.
        matrix = rcm_files.unit_matrix(unit["id"])
        brief = self._revision_brief(instruction, assessment, "rcm", matrix)
        key = planning_capabilities.revision_key(request, matrix)
        row_ids = [
            str(row["id"])
            for row in planning_capabilities._drafted(self.ws, scope, matrix)
        ]
        rows_before = {str(row["id"]): row for row in self.ws.rcm if row["id"] in row_ids}
        cycle = rcm_files.cycle(self.ws, matrix)
        cycle_ref = rcm_files.cycle_ref(matrix)
        covered = rcm_files.scope(self.ws, matrix)
        expected = parent_hashes(
            self.ws,
            [
                "planning:apm",
                *([cycle_ref] if cycle.get("steps") else []),
                *(f"rcm:{row_id}" for row_id in row_ids),
            ],
        )
        target = RcmRevisionExecutorTarget(
            self.ws,
            self.run["id"],
            request_key=key,
            row_ids=tuple(row_ids),
            target_refs=tuple(scope.get("target_refs") or ()),
            instruction=instruction,
            assessment=assessment,
            matrix=matrix,
        )
        focus = rcm_files.focus(self.ws, matrix)
        task = self.add_task(
            "rcm_revision",
            "workflow:rcm_revision"
            if focus is None
            else f"workflow:{rcm_files.unit_id('rcm_revision', matrix)}",
            "Matrix revision" if focus is None else f"Matrix revision: {focus['title']}",
        )

        def context_provider():
            return resolve_context(
                self,
                self.context_resolver,
                capability,
                unit,
                rcm_revision_scope(
                    self.ws, row_ids=row_ids, instruction=brief, matrix=matrix
                ),
            )

        def approval_provider(proposal):
            # One item per change. Approving a keep would be noise, so keeps are
            # not offered; a rejected change becomes a keep, and a rejected
            # addition is dropped — which is the only reading of "no" that
            # leaves every row in scope decided.
            items = []
            for decision in proposal.get("decisions") or []:
                if decision.get("decision") == "keep":
                    continue
                before = rows_before.get(str(decision.get("rcm_id"))) or {}
                changes = decision.get("changes") if isinstance(decision.get("changes"), dict) else {}
                before_fields = {
                    key: before.get(key)
                    for key in changes
                    if isinstance(before.get(key), str) and before.get(key)
                }
                spec = {
                    **dict(decision),
                    "risk": before.get("risk"),
                    "tests": len(before.get("test_refs") or []),
                    **({"before_fields": before_fields} if before_fields else {}),
                }
                items.append(
                    self.proposal_item(
                        f"{str(decision.get('decision')).capitalize()} "
                        f"{decision.get('rcm_id')}: {before.get('risk') or ''}",
                        str(decision.get("reason") or ""),
                        spec,
                    )
                )
            for addition in proposal.get("additions") or []:
                row = dict(addition.get("row") or {})
                items.append(
                    self.proposal_item(
                        f"Add: {row.get('risk') or ''}",
                        str(addition.get("reason") or ""),
                        {"decision": "add", "row": row, "reason": addition.get("reason")},
                    )
                )
            if not items:
                return dict(proposal)
            accepted = self.request_approval("rcm_revision", task, items)
            if not accepted:
                return None
            chosen = {
                str(item["spec"].get("rcm_id")): item["spec"]
                for item in accepted
                if item["spec"].get("decision") != "add"
            }
            decisions = []
            for decision in proposal.get("decisions") or []:
                spec = chosen.get(str(decision.get("rcm_id")))
                if spec is None or decision.get("decision") == "keep":
                    decisions.append({"rcm_id": decision.get("rcm_id"), "decision": "keep", "reason": ""})
                    continue
                decisions.append(
                    {key: spec.get(key) for key in ("rcm_id", "decision", "changes", "into", "reason") if key in spec}
                )
            # A merge whose survivor was rejected into a retire cannot stand.
            surviving = {
                str(item["rcm_id"]) for item in decisions if item["decision"] in ("keep", "revise")
            }
            decisions = [
                {**item, "decision": "keep"}
                if item["decision"] == "merge" and str(item.get("into")) not in surviving
                else item
                for item in decisions
            ]
            additions = [
                {"row": item["spec"].get("row") or {}, "reason": item["spec"].get("reason") or ""}
                for item in accepted
                if item["spec"].get("decision") == "add"
            ]
            return {**dict(proposal), "decisions": decisions, "additions": additions}

        def on_committed(_stage, _unit, outcome) -> None:
            self.ws = target.workspace
            output = (outcome.receipt.output if outcome.receipt else None) or {}
            rows = list(output.get("rows") or [])
            counts = dict(output.get("counts") or {})
            remaining = len(
                [row for row in self.ws.rcm if row["id"] in row_ids]
            ) + int(counts.get("created") or 0)
            changed = ", ".join(
                f"{counts[action]} {label}"
                for action, label in (
                    ("revised", "revised"),
                    ("merged", "merged"),
                    ("retired", "retired"),
                    ("created", "added"),
                )
                if counts.get(action)
            ) or "no change"
            narration.say(
                self.run,
                self.emit,
                f"Revised the matrix as asked: {len(row_ids)} rows in scope, "
                f"{remaining} now ({changed}).",
            )
            for row in rows:
                if row.get("action") == "kept":
                    continue
                before = rows_before.get(str(row.get("id"))) or {}
                self.record_artifact(
                    "rcm",
                    str(row["id"]),
                    str(before.get("semantic_id") or ""),
                    str(row.get("action")),
                    task,
                )
            for flag in output.get("flags") or []:
                self.warn(f"Check RCM revision ({flag.get('row')}): {flag.get('message')}")
            # What the revision left out of date, said rather than discovered.
            revised_with_tests = [
                row["id"]
                for row in rows
                if row.get("action") == "revised"
                and (rows_before.get(str(row["id"])) or {}).get("test_refs")
            ]
            if revised_with_tests:
                self.warn(
                    f"{counted(len(revised_with_tests), 'revised row')} "
                    f"{verb(len(revised_with_tests), 'has', 'have')} tests written "
                    "against the earlier wording; re-specify them "
                    "(tests.specified) to bring them into line."
                )
            unlinked = sum(
                len((rows_before.get(str(row["id"])) or {}).get("test_refs") or [])
                for row in rows
                if row.get("action") == "retired"
            )
            if unlinked:
                self.warn(
                    f"{counted(unlinked, 'test')} lost {verb(unlinked, 'its', 'their')} "
                    "row when it was retired; the tests remain, unlinked."
                )

        return BoundUnitPipeline(
            request=UnitPipelineRequest(
                capability_id=capability.id,
                unit_id=unit["id"],
                worker_id="planning.rcm_revision",
                executor_id="planning.rcm_revision",
                unit_input={
                    "kind": unit.get("kind"),
                    "input_sha1": unit.get("input_sha1"),
                    "parent_refs": list(unit.get("parent_refs") or []),
                    "request_key": key,
                    "row_ids": row_ids,
                    "process_names": cycle_process_names(cycle),
                    "business_cycle": str(cycle.get("name") or ""),
                    "document_types": document_classification.evidence_type_counts(
                        self.ws, covered.get("documents")
                    ),
                    **({"matrix_focus": focus} if focus is not None else {}),
                    **({"matrix_scope": covered} if covered else {}),
                },
                activity={
                    "artifact_refs": [f"rcm:{row_id}" for row_id in row_ids],
                    "task_id": task["id"],
                },
                expected_revision=self.ws.revision,
                expected_parents=expected,
                capability_definition_hash=workflow.capability_definition_hash(capability),
                approval_kind=(
                    "rcm_revision" if self.run["mode"] == "permission" else None
                ),
                proposal_reference=unit.get("proposal_sidecar"),
                receipt_reference=unit.get("receipt_sidecar"),
            ),
            context_provider=context_provider,
            context_identity_provider=lambda manifest: self.context_resolver.execution_identity(
                capability, manifest
            ),
            target=target,
            approval_provider=(
                approval_provider if self.run["mode"] == "permission" else None
            ),
            readiness_provider=lambda: planning_capabilities.matrix_rcm_revision_readiness(
                target.workspace, scope, matrix
            ),
            on_committed=on_committed,
        )

    def _bind_apm_revision(
        self,
        subject: Workspace,
        run: dict,
        capability: workflow.Capability,
        stage: dict,
        unit: dict,
    ) -> BoundUnitPipeline:
        """Bind a requested memorandum revision to the shared ``UnitPipeline``."""

        self.ws = subject
        scope = workflow_scope(self.run)
        instruction, assessment, key = planning_capabilities.revision_request(scope, "apm")
        brief = self._revision_brief(instruction, assessment, "apm")
        current = str(self.ws.planning.get("apm_markdown") or "")
        target = ApmRevisionExecutorTarget(
            self.ws,
            self.run["id"],
            request_key=key,
            instruction=instruction,
            assessment=assessment,
        )
        task = self.add_task("apm_revision", "workflow:apm_revision", "Memorandum revision")

        def context_provider():
            return resolve_context(
                self,
                self.context_resolver,
                capability,
                unit,
                apm_revision_scope(self.ws, instruction=brief),
            )

        def approval_provider(proposal):
            items = [
                self.proposal_item(
                    f"Rewrite section: {section.get('heading')}",
                    str(section.get("reason") or ""),
                    {
                        **dict(section),
                        "before": markdown_sections.section_body(
                            current, str(section.get("heading") or "")
                        ),
                    },
                )
                for section in proposal.get("sections") or []
            ]
            if not items:
                return dict(proposal)
            accepted = self.request_approval("apm_revision", task, items)
            if not accepted:
                return None
            return {
                **dict(proposal),
                "sections": [
                    {key: item["spec"].get(key) for key in ("heading", "markdown", "reason")}
                    for item in accepted
                ],
            }

        def on_committed(_stage, _unit, outcome) -> None:
            self.ws = target.workspace
            output = (outcome.receipt.output if outcome.receipt else None) or {}
            sections = list(output.get("sections") or [])
            narration.say(
                self.run,
                self.emit,
                (
                    f"Revised the memorandum as asked: rewrote "
                    f"{counted(len(sections), 'section')}."
                    if sections
                    else "Read the memorandum; no section needed rewriting for that request."
                ),
            )
            if sections:
                self.record_artifact("planning", "apm", "planning:apm", "revised", task)
            # The cycle and the matrix were read out of the earlier text.
            # Readiness already says so; saying it here is what puts it in
            # front of the auditor who asked for the edit.
            registry = audit_capabilities.REGISTRY
            stale = [
                title
                for capability_id, title in (
                    ("planning.cycle_ready", "cycle design"),
                    ("planning.rcm_ready", "matrix"),
                )
                if registry.get(capability_id).readiness(self.ws, {}).state == "stale"
            ]
            if sections and stale:
                self.warn(
                    f"The {' and the '.join(stale)} {verb(len(stale), 'was', 'were')} "
                    "drawn from the earlier memorandum and now read as out of "
                    "date. Redraft or revise them when the memorandum is settled."
                )

        return BoundUnitPipeline(
            request=UnitPipelineRequest(
                capability_id=capability.id,
                unit_id=unit["id"],
                worker_id="planning.apm_revision",
                executor_id="planning.apm_revision",
                unit_input={
                    "kind": unit.get("kind"),
                    "input_sha1": unit.get("input_sha1"),
                    "parent_refs": list(unit.get("parent_refs") or []),
                    "request_key": key,
                    "sections": markdown_sections.section_headings(current),
                },
                activity={"artifact_refs": [APM_ARTIFACT_REF], "task_id": task["id"]},
                expected_revision=self.ws.revision,
                expected_parents=parent_hashes(self.ws, [APM_ARTIFACT_REF]),
                capability_definition_hash=workflow.capability_definition_hash(capability),
                approval_kind=(
                    "apm_revision" if self.run["mode"] == "permission" else None
                ),
                proposal_reference=unit.get("proposal_sidecar"),
                receipt_reference=unit.get("receipt_sidecar"),
            ),
            context_provider=context_provider,
            context_identity_provider=lambda manifest: self.context_resolver.execution_identity(
                capability, manifest
            ),
            target=target,
            approval_provider=(
                approval_provider if self.run["mode"] == "permission" else None
            ),
            readiness_provider=lambda: capability.readiness(target.workspace, scope),
            on_committed=on_committed,
        )

    def _bind_cycle(
        self,
        subject: Workspace,
        run: dict,
        capability: workflow.Capability,
        stage: dict,
        unit: dict,
    ) -> BoundUnitPipeline:
        """Bind the cycle-design capability to the shared ``UnitPipeline``.

        The vocabularies this turn may name things from travel on the unit
        input, not in the prompt and not through a declared context source:
        the document types the engagement holds, the imported tables and their
        columns, the joins already inferred between them, and the themes the
        memorandum planned. Each is computed locally, and each is hashed into
        ``unit_input_hash`` — so classifying a new document type, or importing
        a table the shape could have used, invalidates a persisted proposal
        rather than leaving one drafted against a smaller world.
        """
        self.ws = subject
        # The matrix this unit designs the cycle of (framework 4f): the
        # default's unit is ``cycle``, another's ``cycle.<MTX-id>``.
        matrix = rcm_files.unit_matrix(unit["id"])
        cycle_ref = rcm_files.cycle_ref(matrix)
        focus = rcm_files.focus(self.ws, matrix)
        expected_apm = parent_hashes(self.ws, ["planning:apm"])
        target = CycleExecutorTarget(
            self.ws,
            self.run["id"],
            allow_auditor_overwrite=self.run["mode"] == "permission",
            matrix=matrix,
        )
        task = self.add_task(
            "cycle",
            "workflow:cycle" if focus is None else f"workflow:{rcm_files.unit_id('cycle', matrix)}",
            "Cycle design" if focus is None else f"Cycle design: {focus['title']}",
        )
        stored_cycle = rcm_files.cycle(self.ws, matrix)
        # What the matrix covers (slice 3): its tables and documents alone,
        # ``None`` for every one. The default covers the engagement.
        covered = rcm_files.scope(self.ws, matrix)
        covered_tables = covered.get("tables")
        covered_documents = covered.get("documents")
        try:
            data_steps = data_map.data_steps(
                data_map.build_data_map(self.ws, covered_tables)
            )
        except Exception:  # noqa: BLE001 - the map informs the shape; it never blocks it
            data_steps = []

        def context_provider():
            return resolve_context(
                self,
                self.context_resolver,
                capability,
                unit,
                cycle_scope(
                    self.ws,
                    instruction=workflow_scope(self.run).get("instruction"),
                    matrix=matrix,
                ),
            )

        def approval_provider(proposal):
            proposals = [
                self.proposal_item(
                    str(proposal.get("name") or "Cycle design"),
                    "The steps of the process, read from the memorandum.",
                    dict(proposal),
                )
            ]
            accepted = self.request_approval("cycle", task, proposals)
            return dict(accepted[0]["spec"]) if accepted else None

        def on_committed(_stage, _unit, outcome) -> None:
            self.ws = target.workspace
            self.run["planning_changes"]["cycle_updated"] += 1
            self.record_artifact(
                "planning", cycle_ref.partition(":")[2], cycle_ref, "updated", task
            )
            output = (outcome.receipt.output if outcome.receipt else {}) or {}
            self._report_cycle_rules(dict(output.get("rules") or {}))
            # A step the memorandum describes but no held document type records
            # is a fact worth seeing rather than an error: the process runs, and
            # this engagement holds nothing that evidences that part of it.
            for step in rcm_files.cycle(self.ws, matrix).get("steps") or []:
                if not step.get("roles"):
                    self.warn(
                        f"Cycle step '{step.get('name')}' has no document type "
                        "recording it, so no cycle test can reach it."
                    )
            committed = rcm_files.cycle(self.ws, matrix)
            if data_steps:
                unrecorded, unclaimed = cycle_record_coverage(committed, data_steps)
                for name in unrecorded:
                    self.warn(
                        f"Cycle step '{name}' has no dated record of its own in the "
                        "tables, so the data cannot show when or whether it happened."
                    )
                for step in unclaimed:
                    self.warn(
                        f"The tables record a step the cycle does not name: "
                        f"{step['table']}.{step['columns'][0]}."
                    )
            if not any(
                population.get("anchor")
                for step in rcm_files.cycle(self.ws, matrix).get("steps") or []
                for population in step.get("populations") or []
            ):
                self.warn(
                    "The cycle names no anchor population, so a cycle test has "
                    "no population to start from."
                )

        def conflict_handler(_stage, _unit, error) -> tuple[str, str] | None:
            if str(error) != CYCLE_EDIT_PRESERVED:
                return None
            self.run.setdefault("planning_revisions", []).append(
                {
                    "kind": "cycle",
                    "status": "proposed",
                    "sidecar": dict(error.proposal_reference or {}),
                }
            )
            self.run["planning_changes"]["cycle_proposed"] += 1
            return ("awaiting_confirmation", "Auditor-owned cycle was preserved.")

        return BoundUnitPipeline(
            request=UnitPipelineRequest(
                capability_id=capability.id,
                unit_id=unit["id"],
                worker_id="planning.cycle",
                executor_id="planning.cycle",
                unit_input={
                    "kind": unit.get("kind"),
                    "input_sha1": unit.get("input_sha1"),
                    "parent_refs": list(unit.get("parent_refs") or []),
                    # The themes the memorandum planned, so each is assigned to
                    # the step that answers it. Derived locally from the same
                    # memorandum the turn is shown, by the same function the
                    # matrix's coverage warnings use.
                    "risk_themes": planning_workers.planned_risk_themes(
                        str(self.ws.planning.get("apm_markdown") or "")
                    ),
                    # The record kinds held, by name and count: what a step's
                    # document roles are chosen from. ``other`` is filtered out
                    # because a role may not name it — a document nothing could
                    # type records no identifiable position in the cycle — and
                    # offering a value the gate then refuses spends the one
                    # repair on a choice this list should never have allowed.
                    "document_types": [
                        entry
                        for entry in document_classification.evidence_type_counts(
                            self.ws, covered_documents
                        )
                        if entry.get("document_type") != "other"
                    ],
                    # What the tables already relate to each other by. The shape
                    # does not author joins — it reads them, so a step whose
                    # population lives on a neighbour's table can say so.
                    "joins": [
                        {
                            "name": join.get("name"),
                            "left": join.get("left"),
                            "right": join.get("right"),
                            "left_on": list(join.get("left_on") or []),
                            "right_on": list(join.get("right_on") or []),
                        }
                        for join in self.ws.joins
                        if covered_tables is None
                        or (
                            analysis_memos.base_tables(self.ws, str(join.get("left") or ""))
                            | analysis_memos.base_tables(self.ws, str(join.get("right") or ""))
                        )
                        <= set(covered_tables)
                    ],
                    # For reuse verbatim. Renaming a step the matrix already
                    # groups its rows by orphans them, so both vocabularies in
                    # play are handed back to the turn that could break them.
                    "existing_steps": cycle_process_names(stored_cycle),
                    # What a matrix other than the default is about: the turn
                    # designs that part of the engagement only. Absent for
                    # the default, whose input is what it always was.
                    **({"matrix_focus": focus} if focus is not None else {}),
                    # What it covers, so a changed scope is a new proposal.
                    **({"matrix_scope": covered} if covered else {}),
                    # The dated steps the tables record, in the order the data
                    # puts them, read from the data map with no model turn.
                    # The turn names which of them each cycle step is; local
                    # code writes the columns.
                    "data_steps": data_steps,
                    "existing_processes": sorted(
                        {
                            str(row.get("process") or "").strip()
                            for row in rcm_files.drafted_rows(self.ws, matrix)
                            if str(row.get("process") or "").strip()
                        }
                    ),
                    # The induced schemas the rules are written in, by digest:
                    # a schema induced or re-derived since moves the unit's
                    # input hash, so a persisted design is never reused as one
                    # written against today's vocabulary.
                    "schema_basis": cycle_rulesets.schema_basis(self.ws, matrix),
                },
                activity={
                    "artifact_refs": [cycle_ref],
                    "task_id": task["id"],
                },
                expected_revision=self.ws.revision,
                expected_parents=expected_apm,
                capability_definition_hash=workflow.capability_definition_hash(capability),
                approval_kind=("cycle" if self.run["mode"] == "permission" else None),
                proposal_reference=unit.get("proposal_sidecar"),
                receipt_reference=unit.get("receipt_sidecar"),
            ),
            context_provider=context_provider,
            context_identity_provider=lambda manifest: self.context_resolver.execution_identity(
                capability, manifest
            ),
            target=target,
            approval_provider=(
                approval_provider if self.run["mode"] == "permission" else None
            ),
            readiness_provider=lambda: planning_capabilities.matrix_cycle_readiness(
                target.workspace, matrix
            ),
            on_committed=on_committed,
            conflict_handler=conflict_handler,
        )

    def _report_cycle_rules(self, output: dict) -> None:
        """Say what the cycle design proposed about its documents.

        The rules are the half of the design a reader cannot see from the
        strip of steps, and proposed is not approved: until they are, no cycle
        test can be generated from them, and a run that ends quietly here reads
        as one that linked the evidence.
        """

        ruleset_id = str(output.get("ruleset_id") or "")
        if ruleset_id and output.get("ruleset_action") == "proposed":
            self.record_artifact("cycle_ruleset", ruleset_id, "", "created", None)
            if output.get("ruleset_status") == "proposed":
                self.warn(
                    f"Cycle rules {ruleset_id} are proposed and await an "
                    "auditor's approval; until they are approved no cycle test "
                    "can be generated from them."
                )
        # A step of the process the rules cannot bind, because its document
        # type carries no identifier field for a join key to reach it by. The
        # shape keeps the step; the ruleset cannot test it.
        for item in output.get("unreachable") or []:
            self.warn(
                f"Cycle role '{item.get('role')}' could not be bound into the "
                f"rules ({item.get('reason') or 'no reason given'}), so no "
                "cycle test reaches that step of the process."
            )
        # Pairs the schemas proposed and review turned down. Usually noise
        # — an address is not a name — but a declined true pair is the one
        # omission an approver cannot see from the rules alone.
        if output.get("declined_pairs"):
            self.warn(
                f"The cycle design declined "
                f"{counted(int(output.get('declined_pairs') or 0), 'field pair')} "
                "the document schemas suggested; each is listed on the ruleset "
                "with its reason, for review before approval."
            )

    def _bind_rcm(
        self,
        subject: Workspace,
        run: dict,
        capability: workflow.Capability,
        stage: dict,
        unit: dict,
    ) -> BoundUnitPipeline:
        """Bind the RCM capability to the shared ``UnitPipeline``.

        The domain-neutral scheduler owns manifest/proposal/receipt persistence,
        proposal reuse, approval, and readiness reevaluation. This binding
        supplies only the RCM-specific declared context, the row-commit executor
        target, per-row approval items, and the post-commit bookkeeping callback
        that translates receipt row actions into planning-change accounting.
        """
        self.ws = subject
        # The matrix this unit drafts (framework 4f): ``rcm`` for the default,
        # ``rcm.<MTX-id>`` for another, written for its focus.
        matrix = rcm_files.unit_matrix(unit["id"])
        focus = rcm_files.focus(self.ws, matrix)
        covered = rcm_files.scope(self.ws, matrix)
        cycle = rcm_files.cycle(self.ws, matrix)
        # The shape joins the memorandum as a guarded parent once one exists.
        # Before that the matrix is guarded on the memorandum alone, which is
        # the state an engagement is in until the cycle stage first runs.
        expected_apm = parent_hashes(
            self.ws,
            ["planning:apm", *([rcm_files.cycle_ref(matrix)] if cycle.get("steps") else [])],
        )
        target = RcmExecutorTarget(
            self.ws,
            self.run["id"],
            allow_auditor_overwrite=self.run["mode"] == "permission",
            matrix=matrix,
        )
        task = self.add_task(
            "rcm",
            "workflow:rcm" if focus is None else f"workflow:{rcm_files.unit_id('rcm', matrix)}",
            "Risk and control matrix" if focus is None else focus["title"],
        )

        def context_provider():
            return resolve_context(
                self,
                self.context_resolver,
                capability,
                unit,
                rcm_scope(
                    self.ws,
                    document_ids=self._curated_document_ids(),
                    instruction=workflow_scope(self.run).get("instruction"),
                    matrix=matrix,
                ),
            )

        def approval_provider(proposal):
            proposed = []
            for raw in proposal.get("rows") or []:
                spec = dict(raw)
                spec["semantic_id"] = str(
                    spec.get("semantic_id")
                    or f"rcm:{slugify(str(spec.get('process') or ''))}:{slugify(str(spec.get('risk') or ''))}"
                )
                proposed.append(
                    self.proposal_item(
                        str(spec.get("risk")), "Risk/control matrix revision.", spec
                    )
                )
            accepted = self.request_approval("rcm", task, proposed)
            rows = [dict(item["spec"]) for item in accepted]
            return {"rows": rows} if rows else None

        def on_committed(_stage, _unit, outcome) -> None:
            self.ws = target.workspace
            for row in (outcome.receipt.output.get("rows") or []) if outcome.receipt else []:
                action = str(row.get("action"))
                if action == "preserved":
                    self.warn(f"Preserved auditor-owned RCM row '{row['id']}'.")
                    self.run["planning_changes"]["rcm_preserved"] += 1
                    continue
                self.run["planning_changes"][f"rcm_{action}"] += 1
                self.record_artifact(
                    "rcm", str(row["id"]), str(row["semantic_id"]), action, task
                )
            # Judgements the gate declined to enforce, because each is right
            # about as often as it is wrong and a regex cannot tell which.
            for flag in (outcome.receipt.output.get("flags") or []) if outcome.receipt else []:
                # A matrix-wide flag (the rating spread) names no row.
                self.warn(
                    f"Check RCM row {flag.get('row_index')}: {flag.get('message')}"
                    if flag.get("row_index")
                    else f"Check the RCM: {flag.get('message')}"
                )
            if focus is not None:
                # The memorandum's themes and populations are the engagement's,
                # answered by the default matrix; a focused matrix owes them
                # nothing, and warning that it skipped them is noise.
                for row in (
                    (outcome.receipt.output.get("quarantined") or [])
                    if outcome.receipt
                    else []
                ):
                    reason = "; ".join(str(item) for item in (row.get("errors") or []))
                    self.warn(
                        f"{focus['title']}: row '{row.get('risk')}' was drafted but "
                        f"not added to the matrix: {reason}"
                    )
                return
            considered = (
                (outcome.receipt.output.get("considered") or [])
                if outcome.receipt else []
            )
            # Rows that were drafted but not committed: the worker could not
            # repair them, or the commit could not place them against an
            # existing row. Warned rather than left in the receipt alone,
            # because a matrix that is quietly one row short reads as complete.
            for row in (
                (outcome.receipt.output.get("quarantined") or [])
                if outcome.receipt
                else []
            ):
                reason = "; ".join(str(item) for item in (row.get("errors") or []))
                self.warn(
                    f"RCM row '{row.get('risk')}' was drafted but not added to "
                    f"the matrix: {reason}"
                )
            # Rows the memorandum still argues for but someone retired. Named,
            # so a matrix that stays short reads as a decision being kept.
            for row in (
                (outcome.receipt.output.get("retired_skipped") or [])
                if outcome.receipt
                else []
            ):
                self.warn(
                    f"RCM row '{row.get('risk')}' was not added back: that risk "
                    "was retired from the matrix. Add it yourself, or ask for a "
                    "revision that restores it."
                )
            # A theme no row mentions at all. Enforced once, and it rejected
            # matrices over the memo's markdown rather than over their coverage
            # — see :func:`unowned_themes`. Reported first because it is the
            # stronger of the two coverage signals.
            for theme in planning_workers.unowned_themes(
                str(self.ws.planning.get("apm_markdown") or ""), rcm_files.drafted_rows(self.ws)
            ):
                if planning_workers.answered_by_considered(theme, considered):
                    continue
                self.warn(
                    f"Check that the matrix covers the planned risk theme "
                    f"'{theme}': no row mentions it. Add a row whose risk and "
                    "control concern it, or record why it needs no control."
                )
            # Reconciliation the matrix passed on a single shared word. Too
            # weak to refuse a matrix over — it flagged three of ten themes on
            # one that covered all of them — and too pointed to discard, since
            # a theme nothing in the matrix discusses is exactly how a planned
            # response becomes no procedure. The auditor decides.
            for theme in planning_workers.weakly_owned_themes(
                str(self.ws.planning.get("apm_markdown") or ""), rcm_files.drafted_rows(self.ws)
            ):
                if planning_workers.answered_by_considered(theme, considered):
                    continue
                self.warn(
                    f"Check that the matrix covers the planned risk theme "
                    f"'{theme}': no row states it in the memorandum's terms."
                )
            # A row asserting that no imported table answers it makes the test
            # worker withhold every schema, so no data test can be generated
            # for it at all. Often right — a bid file is not in a table — and
            # too often wrong to enforce, so the auditor is told and decides.
            profiles = [
                candidate.representations["table_profile"]
                for candidate in apm_table_profile_candidates(
                    self.ws, imported_only=True
                )
            ]
            for row in planning_workers.untested_population_rows(
                profiles, rcm_files.drafted_rows(self.ws)
            ):
                self.warn(
                    f"Check that no population test applies to '{row}': the row "
                    "asserts none does, which makes a data test unreachable for it."
                )

        return BoundUnitPipeline(
            request=UnitPipelineRequest(
                capability_id=capability.id,
                unit_id=unit["id"],
                worker_id="planning.rcm",
                executor_id="planning.rcm",
                unit_input={
                    "kind": unit.get("kind"),
                    "input_sha1": unit.get("input_sha1"),
                    "parent_refs": list(unit.get("parent_refs") or []),
                    # The record kinds this engagement holds, by name and
                    # count. What the attributes call needs to choose an
                    # evidence strategy, and the reason ``types_classified``
                    # is still an edge into this stage. Names only: what those
                    # records *state* is the cycle design's question, and
                    # supplying it here is what had the matrix naming fields it
                    # had never seen a document of.
                    "document_types": document_classification.evidence_type_counts(
                        self.ws, covered.get("documents")
                    ),
                    # The closed vocabulary a row's ``process`` is chosen from,
                    # and the cycle every row belongs to. Both are hashed into
                    # ``unit_input_hash``, so a reshaped cycle invalidates a
                    # persisted proposal — correct, because the vocabulary moved.
                    "process_names": cycle_process_names(cycle),
                    "business_cycle": str(cycle.get("name") or ""),
                    **({"matrix_focus": focus} if focus is not None else {}),
                    **({"matrix_scope": covered} if covered else {}),
                },
                activity={
                    "artifact_refs": ["planning:apm"],
                    "task_id": task["id"],
                },
                expected_revision=self.ws.revision,
                expected_parents=expected_apm,
                capability_definition_hash=workflow.capability_definition_hash(capability),
                approval_kind=("rcm" if self.run["mode"] == "permission" else None),
                proposal_reference=unit.get("proposal_sidecar"),
                receipt_reference=unit.get("receipt_sidecar"),
            ),
            context_provider=context_provider,
            context_identity_provider=lambda manifest: self.context_resolver.execution_identity(
                capability, manifest
            ),
            target=target,
            approval_provider=(
                approval_provider if self.run["mode"] == "permission" else None
            ),
            readiness_provider=lambda: planning_capabilities.matrix_rcm_readiness(
                target.workspace, {}, matrix
            ),
            on_committed=on_committed,
        )

    def _bind_test_generate(
        self,
        subject: Workspace,
        run: dict,
        capability: workflow.Capability,
        stage: dict,
        unit: dict,
    ) -> BoundUnitPipeline:
        """Bind one RCM row's test-generation unit to the shared ``UnitPipeline``.

        The domain-neutral scheduler owns manifest/proposal/receipt persistence,
        proposal reuse, approval, and readiness reevaluation. This binding
        supplies only the row-scoped declared context, the generation commit
        target, per-test approval items, and the post-commit bookkeeping that
        translates receipt actions into planning-change accounting.

        Replaces ``_bind_test_draft``/``_bind_test_spec``: the RCM row is the
        sole guarded parent, since one model turn now decides every test's
        source and writes its complete executable definition in one commit
        (docs/test-capability-merge-plan.md, section 6).
        """
        self.ws = subject
        rcm_id = unit["parent_refs"][0].split(":", 1)[1]
        expected_row = parent_hashes(self.ws, [f"rcm:{rcm_id}"])
        # Re-derived from the run's durable scope rather than read off the unit:
        # a unit record carries its input *hash*, not its input, and the one
        # function below is what the capability used to expand this unit, so the
        # two cannot disagree about which tests were named.
        regenerate_test_ids = named_test_ids_for_row(
            self.ws, (self.run.get("workflow") or {}).get("scope") or {}, rcm_id
        )
        target = TestGenerateExecutorTarget(
            self.ws,
            self.run["id"],
            rcm_id,
            allow_auditor_overwrite=self.run["mode"] == "permission",
            regenerate_test_ids=regenerate_test_ids,
        )
        task = self.add_task(
            "test_specs", "workflow:test_specs", "Executable test specifications"
        )

        def context_provider():
            curated_docs = self._curated_document_ids()
            return resolve_context(
                self,
                self.context_resolver,
                capability,
                unit,
                test_generate_scope(
                    self.ws,
                    rcm_id,
                    document_ids=curated_docs,
                    instruction=workflow_scope(self.run).get("instruction"),
                    shared=self._test_generate_shared(curated_docs),
                ),
            )

        def approval_provider(proposal):
            proposed = [
                self.proposal_item(
                    str(spec.get("title") or spec.get("objective")),
                    f"{spec.get('source')} test for {rcm_id}.",
                    dict(spec),
                )
                for spec in proposal.get("tests") or []
            ]
            accepted = self.request_approval("test_specs", task, proposed)
            tests = [dict(item["spec"]) for item in accepted]
            if not tests:
                return None
            # The row's requirements the approved rules cannot answer travel
            # with whatever tests were accepted: re-routing them is part of
            # the same row decision, not a test anyone approves on its own.
            unsupported = list(proposal.get("unsupported") or [])
            return {
                "tests": tests,
                **({"unsupported": unsupported} if unsupported else {}),
            }

        def on_committed(_stage, _unit, outcome) -> None:
            self.ws = target.workspace
            for item in (
                (outcome.receipt.output.get("tests") or []) if outcome.receipt else []
            ):
                action = str(item.get("action"))
                changes = self.run["planning_changes"]
                # ``.get``: a run created before ``test_retired`` existed
                # resumes without the key.
                changes[f"test_{action}"] = changes.get(f"test_{action}", 0) + 1
                self.record_artifact(
                    str(item["kind"]), str(item["id"]), "", action, None
                )
            output = (outcome.receipt.output if outcome.receipt else {}) or {}
            # A requirement no approved rule could express. The attribute kept
            # its requirement and took the strongest evidence path still open
            # to it, which is the honest outcome and not a silent one.
            for item in output.get("downgraded") or []:
                self.warn(
                    f"Control attribute '{item.get('control_attribute')}' of RCM "
                    f"row {item.get('rcm_id')} asked for transaction-cycle "
                    "evidence that the approved cycle rules cannot express "
                    f"({item.get('reason') or 'no reason given'}), so it was "
                    "re-routed to the strongest path they do support."
                )
            # Answered for some of the records the requirement is about. What
            # could be written as a comparison is contracted and will be
            # tested; this names what will not be, so it is not read as done.
            for item in output.get("partial") or []:
                role = str(item.get("role") or "")
                self.warn(
                    f"Control attribute '{item.get('control_attribute')}' of RCM "
                    f"row {item.get('rcm_id')} is only partly answered by the "
                    "cycle rules"
                    + (f": nothing tests what it asks of '{role}'" if role else "")
                    + f" ({item.get('reason') or 'no reason given'})."
                )
            # A requirement the evidence cannot answer produces no cycle test
            # and no validation error — the generation turn has no move that
            # would change that. Without this the row commits looking complete.
            row = next(
                (item for item in self.ws.rcm if str(item.get("id")) == rcm_id), None
            )
            for warning in cycle_vouching.unanswerable_cycle_requirements(
                self.ws, row or {}
            ):
                self.warn(warning)

        return BoundUnitPipeline(
            request=UnitPipelineRequest(
                capability_id=capability.id,
                unit_id=unit["id"],
                worker_id="tests.generate",
                executor_id="tests.generate",
                unit_input={
                    "kind": unit.get("kind"),
                    "input_sha1": unit.get("input_sha1"),
                    "parent_refs": list(unit.get("parent_refs") or []),
                    **(
                        {"regenerate_test_ids": list(regenerate_test_ids)}
                        if regenerate_test_ids
                        else {}
                    ),
                },
                activity={
                    "artifact_refs": [f"rcm:{rcm_id}"],
                    "task_id": task["id"],
                },
                expected_revision=self.ws.revision,
                expected_parents=expected_row,
                capability_definition_hash=workflow.capability_definition_hash(capability),
                approval_kind=(
                    "test_specs" if self.run["mode"] == "permission" else None
                ),
                proposal_reference=unit.get("proposal_sidecar"),
                receipt_reference=unit.get("receipt_sidecar"),
            ),
            context_provider=context_provider,
            context_identity_provider=lambda manifest: self.context_resolver.execution_identity(
                capability, manifest
            ),
            target=target,
            approval_provider=(
                approval_provider if self.run["mode"] == "permission" else None
            ),
            # Generation fans out one unit per RCM row, so this capability's
            # readiness is only satisfied once every row's unit has committed.
            # Post-commit readiness is therefore evaluated by the stage fold,
            # not per unit.
            readiness_provider=None,
            on_committed=on_committed,
        )

    def _bind_execution(
        self,
        subject: Workspace,
        run: dict,
        capability: workflow.Capability,
        stage: dict,
        unit: dict,
    ) -> BoundUnitPipeline | DeterministicUnitResult:
        """Bind one fieldwork-execution unit to the execution it actually needs.

        This capability fans out into four unit kinds and only one of them —
        document Q&A — asks the model anything. The binding therefore returns a
        ``BoundUnitPipeline`` for that kind and a ``DeterministicUnitResult`` for
        the local ones, which is how a capability with mixed units keeps exactly
        one execution binding.

        Only the datatest branch is audit-specific. Every Document Test unit kind
        is bound by :func:`doc_tests_execution.bind_document_test_unit`, the same
        function the standalone ``doc_tests_workflow_v2`` composition uses, so a
        worklist behaves identically whichever graph scheduled it.
        """
        self.ws = subject
        # Existing execution services combine compute and mutation and check the
        # revision they were handed, so each unit runs against a freshly loaded
        # workspace rather than the subject the stage started with.
        refresh_workspace(self)
        artifact_ref = unit["parent_refs"][-1]
        kind, item_id = artifact_ref.split(":", 1)
        if kind != "datatest":
            task = self.add_task(
                "execution", "workflow:execution", "Fieldwork execution"
            )
            return bind_document_test_unit(self, capability, unit, task=task)
        try:
            outcome = run_data_test(self.ws, item_id)
        except WorkspaceConflict as error:
            return DeterministicUnitResult("conflict", error=str(error))
        if outcome.executed:
            self.emit(
                "workspace_changed",
                {"kind": kind, "id": item_id, "action": "executed"},
            )
        return DeterministicUnitResult(
            outcome.status, (outcome.artifact_ref,), outcome.error
        )

    def _bind_rollup(
        self,
        subject: Workspace,
        run: dict,
        capability: workflow.Capability,
        stage: dict,
        unit: dict,
    ) -> DeterministicUnitResult:
        """Deterministic execution for ``results.rolled_up``.

        Roll-up recomputes each RCM row's derived result and its observations from
        the current execution artifacts and persists only material changes.
        Observation identities are keyed on ``execution_ref``, so a repeated
        roll-up reuses the same observation rows rather than creating duplicates.
        On success the binder emits the ``workspace_changed`` roll-up signal the
        generic deterministic path does not. No model call or approval is involved.
        """
        self.ws = subject
        scope = workflow_scope(self.run)
        # A request that names no row rolls up every criterion, the registers'
        # answers included; naming rows rolls up those rows alone.
        scoped = (
            set(target_rcm_ids(self.ws, scope)) if narrows_rows(self.ws, scope) else None
        )
        try:
            # Said before the roll-up reads them, because a conclusion this run
            # adopted on the auditor's behalf is the part of the result they
            # never got to weigh in on. `roll_up_results` adopts them itself, so
            # this reports rather than performs; by the time it runs there is
            # nothing left for it to find.
            adopted = adopt_pending_conclusions(self.ws, rcm_ids=scoped)
            if adopted:
                self.warn(
                    f"{counted(len(adopted), 'data test')} had run without a "
                    "conclusion; the evaluation's own verdict was adopted and "
                    "stamped as the assistant's, for review."
                )
            refs = roll_up_results(self.ws, rcm_ids=scoped)
        except WorkspaceConflict as error:
            return DeterministicUnitResult("conflict", error=str(error))
        # What the roll-up could not conclude, said by the run that could not
        # conclude it. The rows are derived and the record draws them, but a run
        # that finishes without mentioning them reads as one that finished the
        # work — and the auditor who pressed the button is exactly the reader
        # who needs to know it stopped short of three controls.
        try:
            awaiting = rcm_execution.conclusions_await_auditor(self.ws)
        except Exception:
            awaiting = []
        if awaiting:
            self.warn(
                f"{counted(len(awaiting), 'control')} could not be concluded "
                "from the results as they stand, and the roll-up has nothing "
                "left to adopt for them: each needs a conclusion an auditor "
                "sets, or a stated scope limitation."
            )
        # Roll-up is the first point that can see the fieldwork as a whole, and
        # so the only one that can report the populations it never reached. A
        # per-row conclusion cannot: every row concluded on the tests it had.
        for population in untested_populations(self.ws):
            self.warn(
                f"No executed data test makes a statement about the '{population}' "
                "population; its rows are outside the tested scope."
            )
        self.emit(
            "workspace_changed", {"kind": "rcm", "id": "rollup", "action": "updated"}
        )
        return DeterministicUnitResult("succeeded", tuple(refs))

    def _bind_finding(
        self,
        subject: Workspace,
        run: dict,
        capability: workflow.Capability,
        stage: dict,
        unit: dict,
    ) -> BoundUnitPipeline:
        """Bind one eligible observation's finding-draft unit to the pipeline.

        The binding supplies only the observation-scoped declared context, the
        finding commit target, the approval item, and the post-commit workspace
        signal. Evidence linkage and support validation live in the executor,
        where they run against the committed workspace state.
        """
        self.ws = subject
        observation_id = unit["parent_refs"][0].split(":", 1)[1]
        expected_observation = parent_hashes(self.ws, [f"observation:{observation_id}"])
        # Re-derived from the run's durable scope for the same reason the
        # test binder re-derives its named ids: the unit record carries a hash
        # of its input, not the input.
        # A consolidated lead is redrafted from every member's observation. The
        # lead is the finding drafted from this observation that carries
        # members; its siblings are the members' own source observations, and
        # the brief is what the auditor accepted when they merged.
        lead = next(
            (
                item
                for item in self.ws.findings
                if str(item.get("source_observation_id") or "") == observation_id
                and finding_consolidation.is_lead(item)
            ),
            None,
        )
        sibling_ids: tuple[str, ...] = ()
        brief: dict | None = None
        group: dict | None = None
        observations_by_id = {
            str(item.get("id") or ""): item for item in self.ws.observations
        }
        if lead is not None:
            members = findings_module.consolidation_members(self.ws, lead)
            sibling_ids = tuple(
                findings_module.consolidation_observation_ids(self.ws, lead)
            )
            consolidation = dict(lead.get("consolidation") or {})
            brief = {
                "lead_finding_id": str(lead["id"]),
                "group_id": str(consolidation.get("group_id") or ""),
                "relation": str(consolidation.get("relation") or ""),
                "proposed_title": str(consolidation.get("proposed_title") or lead.get("title") or ""),
                "root_cause_hypothesis": str(consolidation.get("root_cause_hypothesis") or ""),
                "members": [
                    {"id": str(member["id"]), "title": str(member.get("title") or "")}
                    for member in members
                ]
                + [
                    {
                        "id": value,
                        "title": str((observations_by_id.get(value) or {}).get("summary") or ""),
                    }
                    for value in consolidation.get("observations") or []
                ],
            }
        else:
            # A group decided before drafting: this observation leads it and
            # its members were never drafted, so this one draft is the
            # group's finding. Members whose exception has since cleared are
            # left out — a finding cannot stand on them.
            mark = dict(
                (observations_by_id.get(observation_id) or {}).get("consolidation") or {}
            )
            if mark.get("role") == "lead":
                sibling_ids = tuple(
                    value
                    for value in (str(item) for item in mark.get("members") or [])
                    if (observations_by_id.get(value) or {}).get("outcome") == "exception"
                )
                group = {**mark, "members": list(sibling_ids)}
                brief = {
                    "group_id": str(mark.get("group_id") or ""),
                    "relation": str(mark.get("relation") or ""),
                    "proposed_title": str(mark.get("proposed_title") or ""),
                    "root_cause_hypothesis": str(mark.get("root_cause_hypothesis") or ""),
                    "decided_by": str(mark.get("decided_by") or ""),
                    "members": [
                        {
                            "id": value,
                            "title": str((observations_by_id.get(value) or {}).get("summary") or ""),
                        }
                        for value in sibling_ids
                    ],
                }
        target = FindingExecutorTarget(
            self.ws,
            self.run["id"],
            observation_id,
            named_by_request=observation_id
            in named_observation_ids(
                self.ws, (self.run.get("workflow") or {}).get("scope") or {}
            ),
            lead_finding_id=str(lead["id"]) if lead is not None else None,
            group=group if group and sibling_ids else None,
        )
        task = self.add_task("findings", "workflow:findings", "Eligible finding drafts")

        def context_provider():
            return resolve_context(
                self,
                self.context_resolver,
                capability,
                unit,
                finding_draft_scope(
                    self.ws,
                    observation_id,
                    instruction=workflow_scope(self.run).get("instruction"),
                    sibling_observation_ids=sibling_ids,
                    consolidation_brief=brief,
                ),
            )

        def approval_provider(proposal):
            accepted = self.request_approval(
                "finding_drafts",
                task,
                [
                    self.proposal_item(
                        unit["title"],
                        (
                            f"Draft one finding from a group of "
                            f"{counted(len(sibling_ids) + 1, 'exception observation')}."
                            if sibling_ids
                            else "Draft from an exception observation."
                        ),
                        dict(proposal.get("finding") or {}),
                    )
                ],
            )
            return {"finding": dict(accepted[0]["spec"])} if accepted else None

        def on_committed(_stage, _unit, outcome) -> None:
            self.ws = target.workspace
            if outcome.receipt is None:
                return
            self.emit(
                "workspace_changed",
                {
                    "kind": "finding",
                    "id": str(outcome.receipt.output["id"]),
                    "action": "created",
                },
            )

        return BoundUnitPipeline(
            request=UnitPipelineRequest(
                capability_id=capability.id,
                unit_id=unit["id"],
                worker_id="reporting.finding",
                executor_id="reporting.finding",
                unit_input={
                    "kind": unit.get("kind"),
                    "input_sha1": unit.get("input_sha1"),
                    "parent_refs": list(unit.get("parent_refs") or []),
                },
                activity={
                    "artifact_refs": list(unit.get("parent_refs") or []),
                    "task_id": task["id"],
                },
                expected_revision=self.ws.revision,
                expected_parents=expected_observation,
                capability_definition_hash=workflow.capability_definition_hash(capability),
                approval_kind=(
                    "finding_drafts" if self.run["mode"] == "permission" else None
                ),
                proposal_reference=unit.get("proposal_sidecar"),
                receipt_reference=unit.get("receipt_sidecar"),
            ),
            context_provider=context_provider,
            context_identity_provider=lambda manifest: self.context_resolver.execution_identity(
                capability, manifest
            ),
            target=target,
            approval_provider=(
                approval_provider if self.run["mode"] == "permission" else None
            ),
            # Findings fan out one unit per eligible observation, so this
            # capability's readiness only holds once every unit has committed.
            readiness_provider=None,
            on_committed=on_committed,
        )

    def _bind_finding_consolidation(
        self,
        subject: Workspace,
        run: dict,
        capability: workflow.Capability,
        stage: dict,
        unit: dict,
    ) -> BoundUnitPipeline:
        """Bind the one consolidation-review unit to the pipeline.

        Proposal-only, following ``_bind_delta_review``: one model turn over
        every exception observation not yet drafted, a persisted proposal,
        approval in permission mode, and no executor. On commit the groups are
        decided — the auditor's answers in permission mode; in auto mode the
        same-condition groups, whose claim the overlap table settles, and any
        group whose members flag exactly the same records, while any other
        shared-cause group is left to the Findings page — and each accepted
        group is marked on its observations, so the draft stage after this one
        writes it once, as one finding.
        """
        self.ws = subject
        payload = dict(unit.get("input_payload") or {})
        basis = str(payload.get("basis_sha1") or finding_consolidation.basis_sha1(self.ws))
        observation_ids = [str(value) for value in payload.get("observation_ids") or []] or [
            ref.split(":", 1)[1]
            for ref in unit.get("parent_refs") or []
            if str(ref).startswith("observation:")
        ]
        known = {str(item.get("id")) for item in self.ws.observations}
        expected = parent_hashes(
            self.ws, [f"observation:{value}" for value in observation_ids if value in known]
        )
        task = self.add_task(
            "finding_consolidation", "workflow:finding_consolidation", "Finding consolidation"
        )
        permission = self.run["mode"] == "permission"

        def context_provider():
            return resolve_context(
                self,
                self.context_resolver,
                capability,
                unit,
                finding_consolidation_scope(
                    self.ws,
                    observation_ids=observation_ids,
                    instruction=workflow_scope(self.run).get("instruction"),
                ),
            )

        def members_key(group) -> tuple[str, ...]:
            return tuple(sorted(str(value) for value in group.get("observation_ids") or []))

        def approval_provider(proposal):
            groups = list(proposal.get("groups") or [])
            if not groups:
                # Nothing to approve: every exception stands alone, and asking
                # the auditor to approve an empty list is a click for nothing.
                return dict(proposal)
            proposals = [
                self.proposal_item(
                    str(group.get("proposed_title") or "Suggested consolidation"),
                    str(group.get("rationale") or ""),
                    dict(group),
                )
                for group in groups
            ]
            accepted = [
                dict(item["spec"])
                for item in self.request_approval("finding_consolidation", task, proposals)
            ]
            taken = {members_key(group) for group in accepted}
            # A group the auditor declined is answered, not forgotten: it is
            # recorded as dismissed so the same question is not asked again
            # while the exceptions stand as they are.
            return {
                "groups": accepted,
                "dismissed": [dict(group) for group in groups if members_key(group) not in taken],
                "singletons": list(proposal.get("singletons") or []),
            }

        def on_committed(_stage, _unit, outcome) -> None:
            record = UnitSidecarStore(self.ws, self.run["id"]).load_proposal(
                unit["id"], outcome.proposal_reference
            ) or {}
            proposal = dict(record.get("proposal") or {})
            self.ws = self.ws.reload()
            decided: list[dict] = []
            refused: list[str] = []
            for group in proposal.get("groups") or []:
                entry = dict(group)
                if permission:
                    entry.update(decision="accepted", decided_by="auditor")
                elif entry.get("relation") == "same_condition" or flags_identical_records(
                    self.ws, entry.get("observation_ids") or ()
                ):
                    # Accepted on the evidence, not the label: members that
                    # flag exactly the same records are one exception however
                    # the review chose to describe them.
                    entry.update(decision="accepted", decided_by="agent")
                if entry.get("decision") == "accepted":
                    try:
                        finding_consolidation.apply_group(
                            self.ws,
                            entry,
                            basis=basis,
                            decided_by=str(entry["decided_by"]),
                            persist=False,
                        )
                    except WorkspaceError as error:
                        # An observation the review grouped has moved under
                        # it; the group is left for the auditor to decide.
                        entry.update(decision=None, decided_by=None)
                        refused.append(f"{entry.get('proposed_title') or 'A group'}: {error}")
                decided.append(entry)
            decided.extend(
                {**dict(group), "decision": "dismissed", "decided_by": "auditor"}
                for group in proposal.get("dismissed") or []
            )
            self.ws.save()
            saved = finding_consolidation.save(
                self.ws,
                basis,
                {"groups": decided, "singletons": list(proposal.get("singletons") or [])},
                run_id=self.run["id"],
            )
            new_ids = {
                finding_consolidation.group_id(members_key(group)) for group in decided
            }
            groups = [group for group in saved.get("groups") or [] if group.get("group_id") in new_ids]
            accepted = [group for group in groups if group.get("decision") == "accepted"]
            undecided = [group for group in groups if not group.get("decision")]
            merged = sum(len(group.get("observation_ids") or []) for group in accepted)
            detail = (
                f"Grouped {counted(merged, 'exception observation')} into "
                f"{counted(len(accepted), 'finding')}"
                if accepted
                else "Grouped no exceptions"
            )
            if undecided:
                detail += (
                    f"; {counted(len(undecided), 'suggestion')} "
                    f"{verb(len(undecided), 'awaits', 'await')} a decision on the Findings page"
                )
            detail += "."
            if refused:
                detail += " " + " ".join(refused)
            self.task_detail(task, detail)
            self.task_status(task, "completed")
            narration.say(
                self.run,
                self.emit,
                (
                    detail
                    + (
                        " Their observations are drafted separately until you accept one."
                        if undecided
                        else ""
                    )
                    if groups
                    else "Reviewed the exceptions for consolidation: each one stands on its own."
                ),
            )
            self.emit(
                "workspace_changed",
                {"kind": "observation", "id": "consolidation", "action": "updated"},
            )

        def failure_handler(_stage, _unit, error) -> tuple[str, str] | None:
            self.task_status(task, "failed", str(error))
            return None

        return BoundUnitPipeline(
            request=UnitPipelineRequest(
                capability_id=capability.id,
                unit_id=unit["id"],
                worker_id="reporting.finding_consolidation",
                executor_id=None,
                unit_input={
                    "kind": unit.get("kind"),
                    "input_sha1": unit.get("input_sha1"),
                    "parent_refs": list(unit.get("parent_refs") or []),
                    "basis_sha1": basis,
                    "observation_ids": observation_ids,
                },
                activity={
                    "artifact_refs": [f"observation:{value}" for value in observation_ids],
                    "task_id": task["id"],
                },
                expected_revision=self.ws.revision,
                expected_parents=expected,
                capability_definition_hash=workflow.capability_definition_hash(capability),
                approval_kind="finding_consolidation" if permission else None,
                proposal_reference=unit.get("proposal_sidecar"),
                receipt_reference=None,
            ),
            context_provider=context_provider,
            context_identity_provider=lambda manifest: self.context_resolver.execution_identity(
                capability, manifest
            ),
            target=None,
            approval_provider=approval_provider if permission else None,
            readiness_provider=lambda: capability.readiness(
                self.ws, workflow_scope(self.run)
            ),
            on_committed=on_committed,
            failure_handler=failure_handler,
        )

    def _bind_working_papers(
        self,
        subject: Workspace,
        run: dict,
        capability: workflow.Capability,
        stage: dict,
        unit: dict,
    ) -> DeterministicUnitResult:
        """Deterministic execution for ``working_papers.generated``.

        Each unit renders and commits one RCM working paper. Generation is a pure
        projection of current RCM/execution state, and the commit is parent-hash
        guarded, so a changed RCM parent surfaces as a conflict rather than an
        overwrite. No model call or approval is involved.
        """
        self.ws = subject
        rcm_id = unit["parent_refs"][0].split(":", 1)[1]
        try:
            ref = generate_working_paper(self.ws, rcm_id)
        except WorkspaceConflict as error:
            return DeterministicUnitResult("conflict", error=str(error))
        return DeterministicUnitResult("succeeded", (ref,))

    def _bind_report(
        self,
        subject: Workspace,
        run: dict,
        capability: workflow.Capability,
        stage: dict,
        unit: dict,
    ) -> DeterministicUnitResult:
        """Deterministic execution for ``report.working_draft``.

        The workflow assembles the draft from current planning, results, and
        findings, and drafts its three prose sections through this run's
        gateway — each a bounded, budgeted turn that falls back to the
        deterministic section on a rejected response — so the capability has
        no worker of its own. An auditor-edited draft is preserved and its
        regenerated candidate is left for reconciliation, which is what
        ``awaiting_confirmation`` records. On success the binder emits the
        ``workspace_changed`` report signal the generic deterministic path does
        not.

        In auto mode the binder first confirms the findings the report may
        carry. The report takes only confirmed findings, and confirmation was
        otherwise an auditor's act no stage performed, so an auto run drafted
        every finding and then wrote a report stating none had been found.
        Confirming here, immediately before assembly, is what makes the draft
        carry them; the authority came from the auditor choosing auto mode, so
        each record names the agent, not a person.
        """
        self.ws = subject
        if workflow_scope(self.run).get("permission_mode") is False:
            self._auto_confirm_findings()
        ref, requires_reconcile = generate_report_draft(
            self.ws,
            run_id=self.run["id"],
            workflow=self.run.get("workflow"),
            model=lambda system, user: self._llm_content(system, user),
        )
        self.emit(
            "workspace_changed", {"kind": "report", "id": "draft", "action": "updated"}
        )
        if requires_reconcile:
            return DeterministicUnitResult(
                "awaiting_confirmation",
                (ref,),
                "Auditor-edited report preserved; reconcile the generated candidate.",
            )
        return DeterministicUnitResult("succeeded", (ref,))

    def _auto_confirm_findings(self) -> None:
        """Confirm, on the run's authority, every finding the report may carry.

        The checks are :func:`reporting_capabilities.auto_confirmation`'s —
        the same support checks an auditor's confirmation must pass — and a
        finding they hold back is named on the run with its reason, so what
        the report leaves out is legible rather than silent.
        """

        confirmable, held = reporting_capabilities.auto_confirmation(self.ws)
        confirmed: list[str] = []
        for item in confirmable:
            try:
                findings_module.confirm(
                    self.ws,
                    str(item["id"]),
                    confirmed_by=reporting_capabilities.AGENT_CONFIRMER,
                    confirmed_by_kind="agent",
                    persist=False,
                )
            except WorkspaceError as error:
                held.append((item, str(error)))
                continue
            confirmed.append(str(item["id"]))
        if confirmed:
            self.ws.save()
            for finding_id in confirmed:
                self.emit(
                    "workspace_changed",
                    {"kind": "finding", "id": finding_id, "action": "confirmed"},
                )
        for item, reason in held:
            self.warn(
                f"Finding '{item.get('title') or item.get('id')}' was not confirmed "
                f"in auto mode and is left out of the report: {reason}"
            )

    def _bind_unreachable(
        self,
        subject: Workspace,
        run: dict,
        capability: workflow.Capability,
        stage: dict,
        unit: dict,
    ) -> DeterministicUnitResult:
        """The executor for a capability that never expands a unit.

        Registered so the execution registry covers every declared capability,
        and never called: `_run_stage` settles a stage with no units from its
        readiness alone. If this ever raises, the capability grew units it was
        not supposed to have.
        """
        raise WorkspaceError(
            f"Capability '{capability.id}' expands no units and cannot be executed."
        )

    def _bind_cycle_ruleset_approval(
        self,
        subject: Workspace,
        run: dict,
        capability: workflow.Capability,
        stage: dict,
        unit: dict,
    ) -> DeterministicUnitResult:
        """Deterministic execution for ``tests.cycle_ruleset_approved``.

        No model call: the rules were written by the previous stage and the
        statistics a reviewer would read them against are computed in code. What
        this unit supplies is the authority, and the authority came from the
        auditor selecting ``mode: auto`` — so the record says ``agent``, not a
        person's name, and the working paper prints it that way.

        The unit only exists in auto mode; ``_ruleset_approval_units`` expands
        nothing otherwise. Reaching it in permission mode would mean the gate
        had been bypassed, so it refuses rather than trusting the caller.
        """

        self.ws = subject
        if workflow_scope(self.run).get("permission_mode") is not False:
            raise WorkspaceError(
                "Cycle rules can be approved by a run only in auto mode."
            )
        ruleset_id = str((unit.get("input_payload") or {}).get("ruleset_id") or "")
        if not ruleset_id:
            pending = test_capabilities._pending_ruleset(self.ws)
            ruleset_id = str((pending or {}).get("ruleset_id") or "")
        if not ruleset_id:
            # Approved by something else between expansion and execution, or
            # withdrawn. Either way there is nothing left to do and nothing
            # went wrong.
            return DeterministicUnitResult("succeeded")
        try:
            record = cycle_rulesets.approve(
                self.ws,
                ruleset_id,
                approved_by=test_capabilities.AGENT_APPROVER,
                approved_by_kind="agent",
            )
        except WorkspaceError as error:
            return DeterministicUnitResult("failed", error=str(error))
        # The one thing an auditor reads before approving is the fan-out, and
        # this run did not read it. Saying so is what keeps the delegation
        # legible: the rules are effective, and the concerns that would have
        # been raised against them are on the run.
        measured = cycle_measurement.measure(self.ws, record)
        for concern in cycle_measurement.concerns(measured):
            self.warn(
                f"Cycle rule '{concern['rule']}' was approved automatically in "
                f"auto mode with a concern outstanding: {concern['detail']}"
            )
        self.emit(
            "workspace_changed",
            {"kind": "ruleset", "id": ruleset_id, "action": "approved"},
        )
        return DeterministicUnitResult(
            "succeeded", (f"cycle_ruleset:{ruleset_id}",)
        )

    def _bind_verify(
        self,
        subject: Workspace,
        run: dict,
        capability: workflow.Capability,
        stage: dict,
        unit: dict,
    ) -> DeterministicUnitResult:
        """Deterministic execution for ``audit.verified``.

        Verification is read-only: it computes the completion/quality/output
        outcome, records it on the run for the completion projection, and derives
        the terminal unit status from it. No workspace mutation, model call, or
        approval is involved.
        """
        self.ws = subject
        outcome = verify_audit(self.ws)
        self.run["audit_outcome"] = outcome
        if outcome["audit_complete"]:
            return DeterministicUnitResult("succeeded", (VERIFICATION_REF,))
        error = (
            f"Completion status: {outcome['completion_status']}; "
            f"report errors: {outcome['report_quality_errors']}; "
            f"output gates: {len(output_issues(outcome))}."
        )
        return DeterministicUnitResult("blocked", (VERIFICATION_REF,), error)

    # --------------------------------------------------------- interactions
    def _wait_interaction_response(self, interaction: dict) -> dict:
        return self.runtime.wait_for_interaction(interaction)

    def _resolve_interaction_record(self, interaction: dict, response: dict) -> None:
        self.runtime.resolve_interaction(interaction, response)

    # ------------------------------------------------------------ finish
    def _finish_projection(
        self,
        subject: Workspace,
        _workflow_state: dict,
        stages: tuple[dict, ...],
    ) -> FinishProjection:
        """Close the run on real audit outcomes, not on unit bookkeeping.

        A run that executed every unit cleanly can still be incomplete — open
        evidence requests or an unreconciled
        report. Those become `next_outcomes`, the exact input "Continue audit"
        replays, and they are why `completed_with_open_items` is a distinct
        terminal status from `completed`.
        """
        self.ws = subject
        completion = rcm_execution.completion(subject)
        failed = sum(unit.get("status") in {"failed", "conflict"} for stage in stages for unit in stage.get("units") or [])
        open_units = sum(unit.get("status") in {"blocked", "awaiting_input", "awaiting_confirmation"} for stage in stages for unit in stage.get("units") or [])
        open_evidence = [item for item in subject.evidence_requests if item.get("status") == "open"]
        next_outcomes = []
        execution_open = bool(open_evidence) or any(
            stage.get("capability") == "fieldwork.executed"
            and any(
                unit.get("status") in {"blocked", "awaiting_input", "awaiting_confirmation"}
                for unit in stage.get("units") or []
            )
            for stage in stages
        )
        if execution_open:
            next_outcomes.extend(["fieldwork.executed", "results.rolled_up"])
        reconciliation_open = any(
            stage.get("capability") == "report.working_draft"
            and any(unit.get("status") == "awaiting_confirmation" for unit in stage.get("units") or [])
            for stage in stages
        )
        if execution_open or reconciliation_open:
            next_outcomes.extend(["report.working_draft", "audit.verified"])
        self.run["workflow"]["workspace_revision"] = subject.revision
        requires_full_completion = "audit.verified" in self.run["workflow"].get("requested_outcomes", [])
        terminal = fold_terminal_status(
            stages,
            complete=completion["status"] == "completed" or not requires_full_completion,
        )
        if failed:
            self.run["error"] = first_unit_error(
                stages, "One or more workflow units failed."
            )
            # A capability that did not settle is what a follow-up run should
            # reattempt. Without this a partly failed audit closes with nothing
            # to continue, and the only affordance left is a full retry.
            next_outcomes.extend(unsettled_capabilities(stages))
        summary = narration.summary_markdown(
            "Audit workflow",
            [
                ("Requested", [
                    narration.humanize(item)
                    for item in self.run["workflow"]["requested_outcomes"]
                ]),
                ("Completion", None if completion["status"] == "completed" else completion["status"]),
                ("Failed or conflicting units", failed),
                ("Open workflow units", open_units),
                ("Exception observations", sum(
                    item.get("outcome") == "exception"
                    for item in subject.observations
                )),
                ("Open evidence requests", len(open_evidence)),
            ],
        )
        return FinishProjection(
            next_outcomes=tuple(dict.fromkeys(next_outcomes)),
            summary_markdown=summary,
            terminal_status=terminal,
        )


_PARTIAL_DEPENDENCIES = {
    # Relationship diagnosis is local and independent by pair, so one failed
    # diagnostic need not prevent the utility stage from evaluating the rest.
    "data.join_utility_ready": {"data.relationships_inferred"},
    # A safe auto-selected join, a skipped unrelatable pair, or an
    # auditor-held join choice must not withhold analysis of the frames that
    # remain usable. Later analysis capabilities re-expand from the joins that
    # actually committed, matching the standalone analysis workflow. What is
    # deliberately *not* partial is ``data.joins_ready`` in
    # ``data.join_utility_ready``: a pair whose gate never answered has nothing
    # admitting it, and materializing it anyway would bypass the gate outright.
    "analysis.register_ready": {"data.joins_ready"},
    "analysis.definitions_ready": {"analysis.register_ready"},
    "analysis.executed": {"analysis.definitions_ready"},
    # One procedure that would not execute must not withhold the memo. A
    # summary written over the results that did land is the useful artifact,
    # and the procedure that failed is itself reported in "further work".
    "analysis.summarized": {"analysis.executed"},
    # A document the run could not extract or analyze must never stop the audit:
    # planning consumes the document material that exists, which is exactly what
    # the scoped document dependency is for. The document chain's own edges are
    # partial for the same reason — one unanalyzable document does not withhold
    # the analyses of the others.
    "documents.pages_transcribed": {"documents.text_ready"},
    "documents.outline_ready": {
        "documents.text_ready",
        "documents.pages_transcribed",
    },
    "documents.categorized": {"documents.pages_transcribed"},
    "documents.segmented": {"documents.pages_transcribed", "documents.categorized"},
    "documents.types_classified": {"documents.segmented"},
    "documents.analysis_chunks_ready": {
        "documents.text_ready",
        "documents.pages_transcribed",
        "documents.outline_ready",
        "documents.categorized",
    },
    "documents.analysis_groups_merged": {"documents.analysis_chunks_ready"},
    "documents.analysis_generated": {"documents.analysis_groups_merged"},
    # Sources are partial for a related but distinct reason. An auditor can
    # create an engagement, record a brief, and ask for a planning memorandum
    # before importing anything — `test_planning_run_without_tables_and_user_safe_rerun`
    # covers exactly that, and the RCM it produces correctly drafts no tests
    # because there is nothing to test against. The edge is there to *order*
    # sources before planning and to give the record a stage to draw, not to
    # forbid planning from a brief alone.
    "planning.context_ready": {"sources.imported", "documents.analysis_generated"},
    # The cycle takes the same edge for the same reason. It reads the imported
    # tables to name each step's population, but a step *may* have none — that
    # is the ordinary state of a step whose records were never imported — so an
    # engagement with nothing imported still has a process with steps and
    # document roles, and must not have its matrix withheld for lacking
    # populations it was never going to have.
    "planning.cycle_ready": {"sources.imported"},
    # Promotion is additive: it carries an exploratory procedure into a test
    # the engagement would not otherwise have. A fit the model could not make
    # is one test the audit does not gain, and must never withhold the tests it
    # already has — without this, one unsatisfiable placement blocked every
    # data and document test in the engagement.
    "fieldwork.executed": {"tests.specified", "tests.promoted_from_analysis"},
    # Generation has always been able to proceed without a cycle: an RCM row
    # whose transaction-cycle attribute has no approved rules gets a
    # document-question test instead, and the run says so. Permission mode
    # leaves this gate permanently unsettled by design, so a blocking edge here
    # would withhold every test in the engagement — data tests included — to
    # wait on an approval that stage is not allowed to make.
    "tests.specified": {"tests.cycle_ruleset_approved"},
    "results.rolled_up": {"fieldwork.executed"},
    # Grouping before drafting saves turns; it never withholds a draft. A
    # suggestion nobody has decided, or a review that failed, leaves every
    # observation it named to be drafted on its own — the drafts the run would
    # have written without the review.
    "findings.drafted": {"findings.consolidated"},
    "report.working_draft": {"findings.drafted"},
    "audit.verified": {
        "working_papers.generated",
        "report.working_draft",
    },
}


#: What an auditor may answer at a stage review, and what each answer means.
STAGE_REVIEW_OPTIONS = ("continue", "skip", "stop")


def stage_review(
    adapter: "AuditWorkflowExecution",
    capability: workflow.Capability,
    stage: dict,
) -> str:
    """Ask before a stage runs, when the request asked to be asked.

    Permission mode already approves each *proposal*; this approves each
    *stage*, before its first model turn is spent. It exists because the
    cheapest place to stop work that was never wanted is before it is done, and
    because a request carried out by the steering loop can run several stages
    the auditor never named one by one.

    Off unless both are true: the run is in permission mode, and its context
    carries ``review_each_stage``. An auto run never waits here.
    """

    run = adapter.run
    if run.get("mode") != "permission":
        return "continue"
    if not (run.get("context") or {}).get("review_each_stage"):
        return "continue"
    units = list(stage.get("units") or [])
    if not units or stage.get("review_decision"):
        return "continue"
    interaction = next(
        (
            item
            for item in run.get("interactions") or []
            if item.get("type") == "stage_review"
            and item.get("status") == "pending"
            and (item.get("payload") or {}).get("stage_id") == stage.get("id")
        ),
        None,
    )
    if interaction is None:
        interaction = {
            "id": f"int_{uuid.uuid4().hex[:12]}",
            "action_id": f"workflow:stage_review:{stage.get('id')}",
            "type": "stage_review",
            "prompt": (
                f"{stage.get('title') or capability.title} is next: "
                f"{counted(len(units), 'item')}. Continue, skip, or stop?"
            ),
            "options": list(STAGE_REVIEW_OPTIONS),
            "payload": {
                "stage_id": stage.get("id"),
                "capability": capability.id,
                "units": len(units),
            },
            "policy_reason": "You asked to review each stage before it runs.",
            "status": "pending",
            "response": None,
            "actor": None,
            "created_at": store.utcnow(),
            "resolved_at": None,
        }
        run.setdefault("interactions", []).append(interaction)
        adapter.save()
        adapter.emit("checkpoint_request", {"interaction": interaction})
    response = adapter.runtime.wait_for_interaction(interaction)
    decision = _stage_review_decision(response)
    stage["review_decision"] = decision
    if decision == "skip":
        # Marked, not removed: the stage still runs, finds every unit settled,
        # and folds. What was skipped stays visible in the counts and in the
        # account the loop's closing message is composed from.
        for unit in units:
            if unit.get("status") not in {"succeeded", "skipped"}:
                workflow.transition_unit(unit, "skipped")
                adapter.emit("unit_update", {"stage_id": stage.get("id"), "unit": unit})
    adapter.runtime.resolve_interaction(interaction, response)
    adapter.emit(
        "checkpoint_resolved",
        {"interaction_id": interaction["id"], "decision": decision},
    )
    adapter.save()
    if decision == "stop":
        raise Cancelled()
    return decision


def _stage_review_decision(response: Mapping[str, object]) -> str:
    """Read one of the three answers out of whatever shape came back.

    Anything unrecognized continues. Permission mode still approves every
    proposal the stage produces, so continuing on an unclear answer asks again
    at the next boundary rather than acting unasked; skipping or stopping on
    one would discard work nobody declined.
    """

    for key in ("choice", "option", "decision", "text"):
        value = str(response.get(key) or "").strip().casefold()
        for option in STAGE_REVIEW_OPTIONS:
            if value == option or value.startswith(option):
                return option
    options = response.get("options")
    if isinstance(options, (list, tuple)) and options:
        value = str(options[0]).strip().casefold()
        if value in STAGE_REVIEW_OPTIONS:
            return value
    return "continue"


def build_audit_workflow_runner(
    workspace: Workspace,
    run: dict,
    handle,
    *,
    runtime: RunRuntime | None = None,
    context_resolver: ContextResolver | None = None,
) -> WorkflowRunner:
    """Compose the domain-neutral scheduler with temporary audit adapters."""

    adapter = AuditWorkflowExecution(
        workspace,
        run,
        handle,
        runtime=runtime,
        context_resolver=context_resolver,
    )
    unit_pipeline = UnitPipeline(
        runtime=adapter.runtime,
        gateway=adapter.model_gateway,
        workers=WORKERS,
        executors=EXECUTORS,
        sidecars=UnitSidecarStore(workspace, run["id"]),
    )
    # Every audit capability is bound to a native scheduler path. A
    # pipeline-backed capability supplies a per-unit binding the domain-neutral
    # scheduler drives through ``UnitPipeline``; a deterministic one supplies a
    # per-unit computation with no model call. There is no transitional batch
    # handler left.
    _PIPELINE_BINDERS = {
        "planning.context_ready": (
            adapter._bind_planning_context,
            {"worker": "planning.context", "executor": "planning.context"},
        ),
        "planning.apm_ready": (
            adapter._bind_apm,
            {"worker": "planning.apm", "executor": "planning.apm"},
        ),
        "planning.cycle_ready": (
            adapter._bind_cycle,
            {"worker": "planning.cycle", "executor": "planning.cycle"},
        ),
        "planning.rcm_ready": (
            adapter._bind_rcm,
            {"worker": "planning.rcm", "executor": "planning.rcm"},
        ),
        "planning.change_assessed": (
            adapter._bind_delta_review,
            {"worker": "planning.delta_review", "executor": "planning.delta"},
        ),
        "planning.rcm_revised": (
            adapter._bind_rcm_revision,
            {"worker": "planning.rcm_revision", "executor": "planning.rcm_revision"},
        ),
        "planning.apm_revised": (
            adapter._bind_apm_revision,
            {"worker": "planning.apm_revision", "executor": "planning.apm_revision"},
        ),
        "tests.specified": (
            adapter._bind_test_generate,
            {"worker": "tests.generate", "executor": "tests.generate"},
        ),
        "fieldwork.executed": (
            adapter._bind_execution,
            {
                "worker": "fieldwork.document_qa",
                "executor": "fieldwork.document_qa",
                "deterministic": (
                    "fieldwork.data_test_run|fieldwork.document_test_run|"
                    "fieldwork.document_test_review"
                ),
            },
        ),
        "findings.drafted": (
            adapter._bind_finding,
            {"worker": "reporting.finding", "executor": "reporting.finding"},
        ),
        "findings.consolidated": (
            adapter._bind_finding_consolidation,
            {"worker": "reporting.finding_consolidation", "executor": None},
        ),
    }
    # Capabilities whose every unit is deterministic, bound through the
    # scheduler's deterministic execution path.
    _DETERMINISTIC_BINDERS = {
        # `sources.imported` expands no units, so the runner returns before it
        # ever resolves an execution — see `_run_stage`, which short-circuits on
        # an empty unit list. The binding exists because every declared
        # capability must have one, and it raises rather than pretending to
        # work: reaching it would mean the agent had been asked to import,
        # which is the auditor's act and not a thing this system can do.
        "sources.imported": (
            adapter._bind_unreachable,
            {"deterministic": "sources.imported"},
        ),
        "tests.cycle_ruleset_approved": (
            adapter._bind_cycle_ruleset_approval,
            {"deterministic": "tests.cycle_ruleset_approval"},
        ),
        "results.rolled_up": (
            adapter._bind_rollup,
            {"deterministic": "fieldwork.rollup"},
        ),
        "working_papers.generated": (
            adapter._bind_working_papers,
            {"deterministic": "reporting.working_paper"},
        ),
        "report.working_draft": (
            adapter._bind_report,
            {"deterministic": "reporting.report_draft"},
        ),
        "audit.verified": (
            adapter._bind_verify,
            {"deterministic": "reporting.verify"},
        ),
    }
    # Audit retains its durable-join analysis branch while standalone EDA uses
    # analysis-owned alignments. It shares bindings with legacy inputs selected
    # explicitly; APM still does not semantically depend on this branch.
    analysis_adapter = AnalysisWorkflowExecution(
        workspace,
        run,
        handle,
        runtime=adapter.runtime,
        context_resolver=adapter.context_resolver,
        legacy_inputs=True,
    )
    analysis_adapter.unit_pipeline = unit_pipeline
    # Shared methods honor the graph's selected input mode.
    _ANALYSIS_PIPELINE_BINDERS = {
        "data.join_utility_ready": (
            analysis_adapter._bind_join_utility,
            {"worker": "analysis.join_utility", "executor": None},
        ),
        "analysis.register_ready": (
            analysis_adapter._bind_register,
            {"worker": "analysis.reading", "executor": "analysis.register"},
        ),
        "analysis.definitions_ready": (
            analysis_adapter._bind_definitions,
            {"worker": "analysis.definitions", "executor": "analysis.definitions"},
        ),
        "analysis.summarized": (
            analysis_adapter._bind_summary,
            {"worker": "analysis.summary", "executor": "analysis.summary"},
        ),
        "tests.promoted_from_analysis": (
            analysis_adapter._bind_promotion,
            {"worker": "analysis.promotion", "executor": "analysis.promotion"},
        ),
    }
    _ANALYSIS_DETERMINISTIC_BINDERS = {
        "data.relationships_inferred": (
            analysis_adapter._bind_relationships,
            {"deterministic": "analysis.relationships"},
        ),
        "data.joins_ready": (
            analysis_adapter._bind_join,
            {"deterministic": "analysis.join"},
        ),
        "analysis.executed": (
            analysis_adapter._bind_execution,
            {"deterministic": "analysis.execution"},
        ),
        "analysis.profiled": (
            analysis_adapter._bind_profile,
            {"deterministic": "analysis.profile"},
        ),
    }
    # The three document generation capabilities ``planning.context_ready``
    # depends on are declared and implemented once, in the document group. The
    # audit composition binds them through the same execution adapter rather than
    # through a second implementation, sharing this run's runtime and ledger lock
    # so both write one durable record under one lock.
    document_adapter = DocumentWorkflowExecution(
        workspace,
        run,
        handle,
        runtime=adapter.runtime,
        state_lock=adapter._state_lock,
        context_resolver=adapter.context_resolver,
    )
    document_adapter.unit_pipeline = unit_pipeline
    executions = build_document_capability_executions(
        document_adapter, audit_capabilities.AUDIT_DOCUMENT_GROUP.capabilities()
    )
    for capability in audit_capabilities.REGISTRY.all():
        if capability.id in audit_capabilities.AUDIT_DOCUMENT_GROUP.CAPABILITY_IDS:
            continue
        analysis_pipeline_binding = _ANALYSIS_PIPELINE_BINDERS.get(capability.id)
        if analysis_pipeline_binding is not None:
            binder, identity = analysis_pipeline_binding
            executions.register(
                CapabilityExecution(
                    capability_id=capability.id,
                    implementation_hash=workflow.canonical_sha256(
                        {"capability": capability.id, **identity}
                    ),
                    pipeline_binder=binder,
                )
            )
            continue
        analysis_binder = _ANALYSIS_DETERMINISTIC_BINDERS.get(capability.id)
        if analysis_binder is not None:
            binder, identity = analysis_binder
            executions.register(
                CapabilityExecution(
                    capability_id=capability.id,
                    implementation_hash=workflow.canonical_sha256(
                        {"capability": capability.id, **identity}
                    ),
                    deterministic_executor=binder,
                )
            )
            continue
        pipeline_binding = _PIPELINE_BINDERS.get(capability.id)
        if pipeline_binding is not None:
            binder, identity = pipeline_binding
            executions.register(
                CapabilityExecution(
                    capability_id=capability.id,
                    implementation_hash=workflow.canonical_sha256(
                        {"capability": capability.id, **identity}
                    ),
                    pipeline_binder=binder,
                )
            )
            continue
        binder, identity = _DETERMINISTIC_BINDERS[capability.id]
        executions.register(
            CapabilityExecution(
                capability_id=capability.id,
                implementation_hash=workflow.canonical_sha256(
                    {"capability": capability.id, **identity}
                ),
                deterministic_executor=binder,
            )
        )

    def dependency_policy(
        capability_id: str,
        dependency_id: str,
        _dependency_status: str,
    ) -> bool:
        return dependency_id in _PARTIAL_DEPENDENCIES.get(capability_id, set())

    checkpoint_handlers = {
        DOCUMENT_SCOPE_CHECKPOINT: document_adapter._scope_checkpoint,
        ANALYSIS_SCOPE_CHECKPOINT: analysis_adapter._scope_checkpoint,
    }
    stage_checkpoints = {
        **DOCUMENT_STAGE_CHECKPOINTS,
        **ANALYSIS_STAGE_CHECKPOINTS,
    }

    def before_stage(
        subject: Workspace,
        capability: workflow.Capability,
        stage: dict,
    ) -> None:
        adapter.ws = subject
        adapter._clear_stage_caches()
        document_adapter.ws = subject
        analysis_adapter.ws = subject
        checkpoint = stage_checkpoints.get(capability.id)
        if checkpoint is not None and run.get("mode") == "permission":
            checkpoint_handlers[checkpoint]()
        if capability.id == "documents.pages_transcribed":
            document_adapter._warn_transcription_omissions()
        if capability.id == "documents.categorized":
            document_adapter._warn_uncategorized_textless()
        if capability.id == "documents.analysis_groups_merged":
            document_adapter._prepare_group_merge_plan()
        stage_review(adapter, capability, stage)

    scheduler = WorkflowRunner(
        subject=workspace,
        run=run,
        runtime=adapter.runtime,
        registry=audit_capabilities.REGISTRY,
        executions=executions,
        unit_pipeline=unit_pipeline,
        refresh_subject=lambda: refresh_workspace(adapter),
        refresh_limits=lambda _subject: adapter._refresh_dynamic_limits(),
        dependency_policy=dependency_policy,
        before_stage=before_stage,
        stage_checkpoint=stage_checkpoint(adapter),
        milestone_projector=lambda subject, current_run, capability, stage: (
            document_adapter.milestone_projection(
                subject, current_run, capability, stage
            )
            if capability.id in audit_capabilities.AUDIT_DOCUMENT_GROUP.CAPABILITY_IDS
            else analysis_adapter.milestone_projection(
                subject, current_run, capability, stage
            )
            if capability.id in {
                "data.relationships_inferred",
                "data.joins_ready",
                "analysis.register_ready",
                "analysis.definitions_ready",
                "analysis.executed",
            }
            else adapter.milestone_projection(
                subject, current_run, capability, stage
            )
        ),
        finish_evaluator=adapter._finish_projection,
    )
    adapter.scheduler = scheduler
    scheduler.execution_adapter = adapter
    return scheduler
