"""Deterministic executors for audit reporting/verification capabilities.

These executors perform no model calls. ``verify_audit`` is a pure, read-only
computation of the audit-verification outcome; ``generate_working_paper`` renders
and commits one RCM working paper. These bind through the scheduler's
deterministic execution path — ``audit.verified`` (read-only),
``working_papers.generated`` (per-RCM commit), and ``report.working_draft``
(deterministic assembly with auditor-edit reconciliation).

``execute_finding`` is the one registered pipeline executor here: it commits a
finding draft under its observation parent guard after deriving every reference
from the observation itself.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass

from .. import capabilities as audit_capabilities
from ... import artifact_provenance, control_gaps, doc_tests, findings, rcm_execution, report, working_papers
from ...workspace_transactions import ParentConflict, mutate, parent_hashes
from ...workspaces import Workspace, WorkspaceError
from .model import (
    EXECUTORS,
    ExecutorConcurrency,
    ExecutorDefinition,
    ExecutorReconciliation,
    ExecutorRequest,
    ExecutorResult,
)

VERIFICATION_REF = "audit:verification"
WORKING_PAPER_REF_PREFIX = "working_paper"


def working_paper_ref(rcm_id: str) -> str:
    """The stable artifact reference for one RCM working paper."""

    return f"{WORKING_PAPER_REF_PREFIX}:{rcm_id}"


def generate_working_paper(workspace: Workspace, rcm_id: str) -> str:
    """Render and commit one RCM working paper; return its artifact reference.

    Deterministic and self-committing: ``working_papers.generate_rcm`` renders the
    paper from current RCM and linked execution state, then writes it under a
    parent-hash-guarded ``mutate``. A changed RCM parent therefore surfaces as a
    :class:`WorkspaceConflict` instead of overwriting a paper generated against a
    different basis. No model call is involved.
    """

    working_papers.generate_rcm(workspace, rcm_id)
    return working_paper_ref(rcm_id)


REPORT_DRAFT_REF = "report:draft"


def generate_report_draft(
    workspace: Workspace,
    *,
    run_id: str | None = None,
    workflow: Mapping[str, object] | None = None,
    model: report.ModelTurn | None = None,
) -> tuple[str, bool]:
    """Assemble and commit the report working draft; return its ref and whether
    an auditor-edited draft still needs reconciliation.

    The draft is assembled from current planning, results, and findings. With a
    ``model`` — the run's gateway call, supplied by the binder — the
    introduction, conclusion and key-findings sections are drafted through it,
    so those turns are budgeted and recorded with the run; without one the
    draft is deterministic. ``report.generate`` preserves an auditor-edited
    ``markdown`` and records the new candidate as ``generated_markdown``, which
    is what ``requires_reconcile`` reports.
    """

    result = report.generate(
        workspace,
        use_model=model is not None,
        run_id=run_id,
        workflow=dict(workflow or {}) or None,
        model=model,
    )
    return REPORT_DRAFT_REF, bool(result.get("requires_reconcile"))


# The output capabilities whose structural readiness gates audit completion.
_OUTPUT_CAPABILITIES = (
    "working_papers.generated",
    "report.working_draft",
)


def output_issues(outcome: dict) -> list[str]:
    """Output capabilities that are not structurally satisfied."""

    return [
        capability
        for capability, readiness in (outcome.get("output_readiness") or {}).items()
        if readiness.get("state") != "satisfied"
    ]


def verify_audit(workspace: Workspace) -> dict:
    """Compute the deterministic audit-verification outcome (read-only).

    The outcome combines RCM completion, report quality, and the structural
    readiness of the audit's output capabilities. It mutates nothing; the caller
    records it on the run and derives the terminal unit status from it.
    """

    completion = rcm_execution.completion(workspace)
    quality = report.quality_checks(workspace)
    linked_rows = {row["id"] for row in workspace.rcm}
    linked_tests = [
        item
        for item in audit_capabilities.all_tests(workspace)
        if item.get("rcm_id") in linked_rows
    ]
    errors = [
        item for item in quality.get("issues") or [] if item.get("severity") == "error"
    ]
    output_states = {
        capability: audit_capabilities.REGISTRY.get(capability)
        .readiness(workspace, {})
        .payload()
        for capability in _OUTPUT_CAPABILITIES
    }
    issues = [
        capability
        for capability, readiness in output_states.items()
        if readiness.get("state") != "satisfied"
    ]
    return {
        "audit_complete": completion["status"] == "completed"
        and not errors
        and not issues,
        "completion_status": completion["status"],
        "tests_total": len(linked_tests),
        "tests_completed": sum(
            str(item.get("status") or "").startswith("completed")
            for item in linked_tests
        ),
        "tests_review_required": sum(
            item.get("status") == "review_required" for item in linked_tests
        ),
        "tests_blocked": sum(
            item.get("status") == "blocked" for item in linked_tests
        ),
        "tests_unspecified": sum(
            item.get("status") == "draft" for item in linked_tests
        ),
        "data_tests_executed": sum(
            bool(item.get("last_run"))
            for item in workspace.data_tests
            if item.get("rcm_id")
        ),
        "document_tests_executed": sum(
            item.get("status") == "completed"
            for item in doc_tests.list_tests(workspace)
            if item.get("rcm_id")
        ),
        "cycle_tested_items": sum(
            int(doc_tests.result_rollup(item).get("tested_items") or 0)
            for item in linked_tests
            if doc_tests.is_cycle_test(item)
        ),
        "cycle_failed_items": sum(
            int(doc_tests.result_rollup(item).get("failed_items") or 0)
            for item in linked_tests
            if doc_tests.is_cycle_test(item)
        ),
        "cycle_assertion_mismatches": sum(
            int(doc_tests.result_rollup(item).get("assertion_mismatches") or 0)
            for item in linked_tests
            if doc_tests.is_cycle_test(item)
        ),
        # Exceptions are recorded outcomes, not unresolved auditor gates.
        "recorded_exception_observations": sum(
            item.get("outcome") == "exception" for item in workspace.observations
        ),
        "supported_findings": sum(
            item.get("auditor_confirmed")
            and not findings.support_issues(workspace, item)
            for item in workspace.findings
        ),
        "draft_findings": sum(
            not item.get("auditor_confirmed") for item in workspace.findings
        ),
        "report_quality_ok": not errors,
        "report_quality_errors": len(errors),
        "output_readiness": output_states,
        "open_gate_count": int((completion.get("coverage") or {}).get("issue_count") or 0)
        + len(completion.get("incomplete_outcomes") or [])
        + len(completion.get("blank_conclusions") or [])
        + len(completion.get("blocked_without_plan") or [])
        + len(completion.get("rcm_without_conclusion") or [])
        + len(completion.get("pending_cycle_dispositions") or [])
        + len(errors)
        + len(issues),
    }


# --------------------------------------------------------------------------- #
# reporting.finding executor (P7H.2)
# --------------------------------------------------------------------------- #
FINDING_EXECUTOR_ID = "reporting.finding"
# What an accepted proposal may write: the finding's title, its severity, the
# Markdown narrative whose sections the finding template defines, and the flag
# that formally defers root cause. Every reference field — RCM, test, execution,
# and evidence — is derived from the observation.
FINDING_FIELDS = ("title", "severity", "narrative", "cause_pending")


def _sha256_text(value: str) -> str:
    return f"sha256:{hashlib.sha256(value.encode('utf-8')).hexdigest()}"


def finding_ref(finding_id: str) -> str:
    """The stable artifact reference for one durable finding."""

    return f"finding:{finding_id}"


def finding_semantic_id(observation_id: str) -> str:
    return f"finding:observation:{observation_id}"


def consolidated_semantic_id(group_id: str) -> str:
    """The semantic identity a lead takes once it is redrafted from its group."""
    return f"finding:consolidated:{group_id}"


def finding_stable_id(semantic: str) -> str:
    return "F-" + hashlib.sha1(semantic.encode()).hexdigest()[:6].upper()


@dataclass
class FindingExecutorTarget:
    """Mutable target for one observation's finding-draft commit."""

    workspace: Workspace
    run_id: str
    observation_id: str
    #: Whether the auditor named this finding, or the observation under it, in
    #: the request. Naming it is the permission to replace it — the same rule a
    #: named test is replaced under. It does not extend to any other draft.
    named_by_request: bool = False
    #: The consolidated lead this observation heads, when the unit is a lead
    #: redraft. The narrative lands on that finding and its unioned references
    #: are kept; the observation-derived id is not used.
    lead_finding_id: str | None = None
    #: The group this observation leads when it was decided before drafting:
    #: its ``consolidation`` mark, with ``members`` narrowed to the member
    #: observations still exceptions. The draft is the group's one finding,
    #: standing on every member's references.
    group: Mapping[str, object] | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.workspace, Workspace):
            raise ValueError("Finding executor target requires a Workspace.")
        for field_name in ("run_id", "observation_id"):
            value = str(getattr(self, field_name) or "").strip()
            if not value:
                raise ValueError(f"Finding executor target requires a {field_name}.")
            setattr(self, field_name, value)
        if not isinstance(self.named_by_request, bool):
            raise ValueError("named_by_request must be a boolean.")
        self.lead_finding_id = str(self.lead_finding_id or "").strip() or None
        if self.group is not None and not str(self.group.get("group_id") or ""):
            raise ValueError("A grouped finding target requires its group id.")


def _validated_finding(
    request: ExecutorRequest,
    target: object,
) -> tuple[FindingExecutorTarget, dict, str]:
    if not isinstance(target, FindingExecutorTarget):
        raise WorkspaceError("Finding executor requires a FindingExecutorTarget.")
    parent_ref = f"observation:{target.observation_id}"
    if set(request.expected_parents) != {parent_ref}:
        raise WorkspaceError(
            "Finding executor requires exactly its observation parent hash."
        )
    raw = request.proposal.get("finding")
    if not isinstance(raw, Mapping):
        raise WorkspaceError("The accepted finding proposal is empty.")
    draft = {key: raw[key] for key in FINDING_FIELDS if key in raw}
    if not str(draft.get("title") or "").strip():
        raise WorkspaceError("The accepted finding proposal has no title.")
    if target.lead_finding_id:
        lead = next(
            (
                item
                for item in target.workspace.findings
                if str(item.get("id")) == target.lead_finding_id
            ),
            None,
        )
        group_id = str(((lead or {}).get("consolidation") or {}).get("group_id") or "")
        return target, draft, consolidated_semantic_id(group_id or target.lead_finding_id)
    if target.group is not None:
        return target, draft, consolidated_semantic_id(str(target.group["group_id"]))
    return target, draft, finding_semantic_id(target.observation_id)


def _observation(workspace: Workspace, observation_id: str) -> dict:
    observation = next(
        (
            item
            for item in workspace.observations
            if str(item.get("id")) == observation_id
        ),
        None,
    )
    if observation is None:
        raise WorkspaceError(f"Observation '{observation_id}' not found.")
    return observation


def _finding_result(
    request: ExecutorRequest,
    workspace: Workspace,
    *,
    revision_before: int,
    item: Mapping[str, object],
) -> ExecutorResult:
    refs = [finding_ref(str(item["id"]))]
    return ExecutorResult(
        executor_id=request.executor_id,
        capability_id=request.capability_id,
        unit_id=request.unit_id,
        workspace_revision_before=revision_before,
        workspace_revision_after=workspace.revision,
        artifact_refs=refs,
        applied_parents=dict(request.expected_parents),
        postcondition_hashes=parent_hashes(workspace, refs),
        output={
            "status": "created",
            "id": str(item["id"]),
            "semantic_id": str(item.get("semantic_id") or ""),
            "action": "created",
        },
    )


def _commit_lead_redraft(
    fresh: Workspace,
    target: FindingExecutorTarget,
    draft: dict,
    semantic: str,
    observation: dict,
    *,
    request: ExecutorRequest,
) -> dict:
    """Write a redrafted narrative onto a consolidated lead.

    The lead keeps its id and the references ``findings.consolidate`` unioned
    from every member; only what the worker was asked for changes — title,
    severity, narrative, the deferred-cause flag — and the lead's semantic id
    becomes the group's, so a second redraft of the same group resolves to
    the same finding. The observation guard still holds: the unit was
    expanded over the lead's own observation.
    """
    lead = next(
        (item for item in fresh.findings if str(item.get("id")) == target.lead_finding_id),
        None,
    )
    if lead is None:
        raise WorkspaceError(f"Lead finding '{target.lead_finding_id}' not found.")
    consolidation = dict(lead.get("consolidation") or {})
    if consolidation.get("role") != "lead":
        raise WorkspaceError(
            f"Finding '{target.lead_finding_id}' is not a consolidated lead."
        )
    if str(lead.get("source_observation_id") or "") != target.observation_id:
        raise WorkspaceError(
            f"Observation '{target.observation_id}' is not the lead's own observation."
        )
    known_obs = {str(row.get("id") or "") for row in fresh.observations}
    members = [
        f"observation:{value}"
        for value in findings.consolidation_observation_ids(fresh, lead)
        if value in known_obs
    ]
    candidate = {
        **lead,
        **draft,
        "semantic_id": semantic,
        "agent_run_id": target.run_id,
        "auditor_confirmed": False,
        "consolidation": {**consolidation, "narrative_pending": False},
        "provenance": artifact_provenance.stamp(
            request,
            run_id=target.run_id,
            derived_from={
                **dict(request.expected_parents),
                **parent_hashes(fresh, members),
            },
        ),
    }
    issues = findings.support_issues(fresh, candidate)
    if issues:
        raise WorkspaceError(
            "Finding draft failed support validation: " + "; ".join(issues)
        )
    lead.update(candidate)
    # A redrafted narrative is a new statement nobody has confirmed, whoever
    # confirmed the old one.
    findings.clear_confirmation(lead)
    lead["created_by"] = "agent"
    lead["source"] = "agent"
    lead["updated"] = fresh._updated_now()
    fresh.save()
    return lead


def execute_finding(request: ExecutorRequest, raw_target: object) -> ExecutorResult:
    """Commit one accepted finding draft under its observation parent guard.

    Every reference the finding carries — RCM row, test, execution
    result, and the immutable evidence anchor — is derived from the current
    observation rather than taken from the proposal, and the draft must pass
    deterministic support validation before it is written. The finding id is
    derived from the observation, so a repeated commit is idempotent instead of
    creating a second draft for the same observation.
    """
    target, draft, semantic = _validated_finding(request, raw_target)
    state: dict[str, int] = {}

    def commit(fresh: Workspace) -> dict:
        state["revision_before"] = fresh.revision
        observation = _observation(fresh, target.observation_id)
        if target.lead_finding_id:
            return _commit_lead_redraft(
                fresh, target, draft, semantic, observation, request=request
            )
        references = findings.observation_references(
            fresh, observation, run_id=target.run_id
        )
        known_obs = {str(row.get("id") or "") for row in fresh.observations}
        group_members = [
            f"observation:{value}"
            for value in (target.group or {}).get("members") or []
            if str(value) in known_obs
        ]
        item = {
            **draft,
            "id": finding_stable_id(semantic),
            "semantic_id": semantic,
            "agent_run_id": target.run_id,
            "source_observation_id": target.observation_id,
            "procedure_refs": [],
            # ``covered_test_refs`` names the duplicate tests on this row whose
            # exception this finding answers. Recorded so the record says so;
            # see `findings.covered_test_refs`.
            **references,
            "auditor_confirmed": False,
            # Derived from the observation the commit was guarded on and, for a
            # group, from every member observation it reports.
            "provenance": artifact_provenance.stamp(
                request,
                run_id=target.run_id,
                derived_from={
                    **dict(request.expected_parents),
                    **parent_hashes(fresh, group_members),
                },
            ),
        }
        if observation.get("classification") == control_gaps.CLASSIFICATION:
            # A risk with no control: what the row's completed tests flagged is
            # the risk occurring, folded into this finding (``covered_by`` the
            # gap), so it stands on those results as well as the gap without
            # failing support validation over an incomplete supplementary test.
            findings.union_references(
                item,
                *(
                    findings.observation_references(fresh, value, run_id=target.run_id)
                    for value in findings.folded_control_gap_observations(
                        fresh, target.observation_id
                    )
                ),
            )
        if target.group is not None:
            # One finding for the whole group: every member's references join
            # the lead's, and the record says which observations it reports.
            members = [str(value) for value in target.group.get("members") or []]
            by_id = {str(value.get("id") or ""): value for value in fresh.observations}
            findings.union_references(
                item,
                *(
                    findings.observation_references(fresh, by_id[value], run_id=target.run_id)
                    for value in members
                    if value in by_id
                ),
            )
            item["rcm_semantic_refs"] = findings.rcm_semantic_refs(
                fresh,
                item["rcm_refs"],
                [
                    by_id[value].get("rcm_semantic_id")
                    for value in [target.observation_id, *members]
                    if value in by_id
                ],
            )
            item["consolidation"] = {
                key: target.group.get(key)
                for key in (
                    "group_id", "relation", "basis_sha1", "decided_by", "decided_at",
                    "proposed_title", "root_cause_hypothesis",
                )
            } | {
                "role": "lead",
                "members": [],
                "observations": [value for value in members if value in by_id],
                "narrative_pending": False,
            }
        issues = findings.support_issues(fresh, item)
        if issues:
            raise WorkspaceError(
                "Finding draft failed support validation: " + "; ".join(issues)
            )
        existing = next(
            (
                candidate for candidate in fresh.findings
                if candidate.get("semantic_id") == semantic
                or candidate.get("id") == item["id"]
            ),
            None,
        )
        if existing is None:
            return findings.add(fresh, item, source="agent")
        if existing.get("source") != "agent" and not target.named_by_request:
            raise WorkspaceError("A manually maintained finding cannot be regenerated.")
        # Keep the stable finding identity and creation record while replacing
        # the agent-authored draft from the current observation and evidence.
        existing.update(item)
        findings.clear_confirmation(existing)
        existing["created_by"] = "agent"
        existing["source"] = "agent"
        existing["updated"] = fresh._updated_now()
        fresh.save()
        return existing

    committed = mutate(
        target.workspace,
        commit,
        expected_parents=request.expected_parents,
    )
    target.workspace = committed.workspace
    return _finding_result(
        request,
        committed.workspace,
        revision_before=state["revision_before"],
        item=committed.value,
    )


def reconcile_finding(
    request: ExecutorRequest,
    raw_target: object,
) -> ExecutorReconciliation:
    """Classify an interrupted finding commit without changing workspace state.

    Writing a finding does not change the guarded observation, so parent
    equality cannot prove the commit never ran. The observation-derived finding
    id does: when this run's draft for that observation already exists, the
    commit is proven applied.
    """
    target, _draft, semantic = _validated_finding(request, raw_target)
    parent_ref = f"observation:{target.observation_id}"
    current = Workspace(target.workspace.root)
    current_parent = parent_hashes(current, [parent_ref])[parent_ref]
    expected_parent = request.expected_parents[parent_ref]
    if current_parent != expected_parent:
        return ExecutorReconciliation(
            "conflict",
            reason=str(
                ParentConflict(
                    parent_ref, expected_parent, current_parent, current.revision
                )
            ),
        )
    existing = next(
        (
            item
            for item in current.findings
            if item.get("semantic_id") == semantic
            or item.get("id") == finding_stable_id(semantic)
        ),
        None,
    )
    if target.lead_finding_id:
        # A lead redraft rewrites a finding that already exists, so its
        # presence proves nothing; the group semantic id it takes on commit is
        # what says the redraft landed.
        existing = next(
            (
                item
                for item in current.findings
                if item.get("id") == target.lead_finding_id
                and item.get("semantic_id") == semantic
                and not (item.get("consolidation") or {}).get("narrative_pending", False)
            ),
            None,
        )
    if existing is None or current.revision <= request.expected_revision:
        return ExecutorReconciliation("not_applied")
    if existing.get("agent_run_id") != target.run_id:
        return ExecutorReconciliation(
            "conflict",
            reason="A different finding already covers this observation.",
        )
    target.workspace = current
    return ExecutorReconciliation(
        "already_applied",
        result=_finding_result(
            request,
            current,
            revision_before=max(request.expected_revision, current.revision - 1),
            item=existing,
        ),
        reason="The accepted finding draft already holds.",
    )


FINDING_EXECUTOR = ExecutorDefinition(
    executor_id=FINDING_EXECUTOR_ID,
    concurrency=ExecutorConcurrency("parent_hashes"),
    implementation=execute_finding,
    reconciler=reconcile_finding,
)

EXECUTORS.register(FINDING_EXECUTOR)


__all__ = [
    "FINDING_EXECUTOR",
    "FINDING_EXECUTOR_ID",
    "FINDING_FIELDS",
    "FindingExecutorTarget",
    "REPORT_DRAFT_REF",
    "VERIFICATION_REF",
    "WORKING_PAPER_REF_PREFIX",
    "execute_finding",
    "finding_ref",
    "finding_semantic_id",
    "finding_stable_id",
    "generate_report_draft",
    "generate_working_paper",
    "output_issues",
    "reconcile_finding",
    "verify_audit",
    "working_paper_ref",
]
