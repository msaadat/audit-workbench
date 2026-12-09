"""Registered ``risk.revision`` executor for committing accepted risk assessment
revisions atomically under parent-hash concurrency guards (§5.3).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from ... import artifact_provenance
from ...audit_plan import store as plan_store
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

RISK_REVISION_EXECUTOR_ID = "risk.revision"


@dataclass
class RiskRevisionExecutorTarget:
    """Mutable target for one risk-assessment revision commit."""

    workspace: Workspace
    run_id: str
    year: int
    instruction: str

    def __post_init__(self) -> None:
        if not isinstance(self.workspace, Workspace):
            raise ValueError("Risk revision target requires a Workspace.")
        if not str(self.run_id or "").strip():
            raise ValueError("Risk revision target requires a run_id.")
        self.year = int(self.year)
        self.instruction = str(self.instruction or "").strip()


def _plain(value: object) -> object:
    if isinstance(value, Mapping):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    return value


def _validated(request: ExecutorRequest, raw_target: object) -> RiskRevisionExecutorTarget:
    if not isinstance(raw_target, RiskRevisionExecutorTarget):
        raise WorkspaceError("The risk revision executor requires a RiskRevisionExecutorTarget.")
    if not isinstance(request.proposal, Mapping):
        raise WorkspaceError("The accepted risk revision proposal must be a mapping.")
    return raw_target


def _assessment_ref(year: int) -> str:
    return f"audit_plan:assessment.{int(year)}"


def _result(
    request: ExecutorRequest,
    workspace: Workspace,
    *,
    revision_before: int,
    year: int,
    outcome: Mapping[str, object],
) -> ExecutorResult:
    refs = [_assessment_ref(year)]
    return ExecutorResult(
        executor_id=request.executor_id,
        capability_id=request.capability_id,
        unit_id=request.unit_id,
        workspace_revision_before=revision_before,
        workspace_revision_after=workspace.revision,
        artifact_refs=refs,
        applied_parents=dict(request.expected_parents),
        postcondition_hashes=parent_hashes(workspace, refs),
        output={"status": "ok", **dict(outcome)},
    )


def execute_risk_revision(
    request: ExecutorRequest, raw_target: object
) -> ExecutorResult:
    """Commit accepted drivers and unit score changes under parent-hash guard."""
    target = _validated(request, raw_target)
    proposal = _plain(request.proposal)
    assert isinstance(proposal, dict)
    drivers = list(proposal.get("drivers") or [])
    unit_changes = list(proposal.get("unit_changes") or [])
    state: dict[str, int] = {}

    def commit(fresh: Workspace) -> dict:
        state["revision_before"] = fresh.revision
        return plan_store.apply_revision_commit(
            fresh,
            target.year,
            drivers=drivers,
            unit_changes=unit_changes,
            run_id=target.run_id,
            instruction=target.instruction,
            provenance=artifact_provenance.stamp(request, run_id=target.run_id),
        )

    committed = mutate(
        target.workspace,
        commit,
        expected_parents=request.expected_parents,
    )
    target.workspace = committed.workspace
    return _result(
        request,
        committed.workspace,
        revision_before=state["revision_before"],
        year=target.year,
        outcome=committed.value,
    )


def reconcile_risk_revision(
    request: ExecutorRequest, raw_target: object
) -> ExecutorReconciliation:
    """Classify an interrupted revision commit without mutating anything."""
    target = _validated(request, raw_target)
    current = Workspace(target.workspace.root)
    raw = plan_store._load_raw(current, target.year)
    stamped = ((raw.get("last_revision_provenance") or {}).get("produced_by") or {})
    if stamped.get("proposal_hash") == request.proposal_hash:
        target.workspace = current
        return ExecutorReconciliation(
            "already_applied",
            result=_result(
                request,
                current,
                revision_before=max(request.expected_revision, current.revision - 1),
                year=target.year,
                outcome={"reconciled": True},
            ),
            reason="This revision proposal was already committed.",
        )

    now = parent_hashes(current, list(request.expected_parents))
    moved = [ref for ref, value in request.expected_parents.items() if now.get(ref) != value]
    if moved:
        ref = moved[0]
        return ExecutorReconciliation(
            "conflict",
            reason=str(
                ParentConflict(ref, request.expected_parents[ref], now.get(ref), current.revision)
            ),
        )
    return ExecutorReconciliation("not_applied")


RISK_REVISION_EXECUTOR = ExecutorDefinition(
    executor_id=RISK_REVISION_EXECUTOR_ID,
    concurrency=ExecutorConcurrency("parent_hashes"),
    implementation=execute_risk_revision,
    reconciler=reconcile_risk_revision,
)

EXECUTORS.register(RISK_REVISION_EXECUTOR)


__all__ = [
    "RISK_REVISION_EXECUTOR",
    "RISK_REVISION_EXECUTOR_ID",
    "RiskRevisionExecutorTarget",
    "execute_risk_revision",
    "reconcile_risk_revision",
]
