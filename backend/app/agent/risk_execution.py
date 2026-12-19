"""Risk-assessment revision composition of the domain-neutral workflow scheduler (§5.3).

Runs one bounded model turn through the ``UnitPipeline``:
  1. Resolves the ``risk.universe`` context preset (methodology, in-scope units
     with lexical narrowing when over budget, current drivers, attached docs,
     and the auditor's instruction).
  2. Invokes the registered ``risk.revision`` worker, whose deterministic
     semantic validator verifies every factor, bound, ``from`` score match,
     reason, and override policy before writing the durable proposal sidecar.
  3. Computes exact Polars before -> after projections (score, rating, due,
     coverage movement) and pauses at an approval gate in ``permission`` mode
     so the auditor can accept or reject each driver and each unit change
     individually.
  4. Commits accepted changes atomically through the ``risk.revision`` executor
     under parent-hash guards and writes the durable receipt.

Because the proposal sidecar is persisted before the approval gate, crashing or
restarting after the proposal is written resumes at review without re-billing.
"""

from __future__ import annotations

import threading
from typing import Any

from ..audit_plan.revision_preview import project_revision_proposal
from ..text import counted
from ..workspace_transactions import parent_hashes
from ..workspaces import Workspace, WorkspaceError
from . import narration, workflow
from .base import BaseRunner
from .capabilities import RISK_ASSESSMENT_REGISTRY
from .capabilities.risk_assessment import RiskRevisionRequest, resolve_revision_request
from .context import ContextResolver
from .context.risk_scope import (
    omitted_units,
    risk_universe_scope_with_intelligence,
)
from .executors import EXECUTORS
from .executors.risk_revision import (
    RISK_REVISION_EXECUTOR_ID,
    RiskRevisionExecutorTarget,
)
from .execution_support import refresh_workspace, resolve_context, workflow_scope
from .runtime import (
    BoundUnitPipeline,
    CapabilityExecution,
    CapabilityExecutionRegistry,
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
from .workers.risk_revision import RISK_REVISION_WORKER_ID

#: One model turn + one bounded repair turn, with headroom.
RISK_MODEL_TURNS = 4


class RiskWorkflowExecution(BaseRunner):
    """The ``risk.revised`` binding and closing summary projection."""

    stage_titles = {"risk_revision": "Risk assessment revision"}

    def __init__(
        self,
        workspace: Workspace,
        run: dict,
        handle,
        *,
        runtime: RunRuntime | None = None,
        state_lock: threading.RLock | None = None,
        context_resolver: ContextResolver | None = None,
    ):
        super().__init__(workspace, run, handle, runtime=runtime, state_lock=state_lock)
        self.context_resolver = context_resolver or ContextResolver()
        self.sidecars = UnitSidecarStore(workspace, run["id"])
        self.unit_pipeline: UnitPipeline | None = None
        self.scheduler: WorkflowRunner | None = None

    def _refresh_dynamic_limits(self) -> None:
        self.update_limits(
            {
                "max_model_turns": RISK_MODEL_TURNS,
                "max_estimated_prompt_tokens": RISK_MODEL_TURNS * 45_000,
                "max_completion_tokens": RISK_MODEL_TURNS * 8_000,
            },
            grow_only=True,
        )

    def _request_from_scope(self) -> RiskRevisionRequest:
        scope = dict(workflow_scope(self.run))
        context = dict(self.run.get("context") or {})
        if "year" not in scope and context.get("year") is not None:
            scope["year"] = context["year"]
        if "document_ids" not in scope and context.get("document_ids"):
            scope["document_ids"] = list(context["document_ids"])
        if not scope.get("instruction"):
            scope["instruction"] = str(
                context.get("instruction")
                or (self.run.get("command") or {}).get("text")
                or ""
            )
        return resolve_revision_request(self.ws, scope)

    def _bind_revision(
        self,
        subject: Workspace,
        run: dict,
        capability: workflow.Capability,
        stage: dict,
        unit: dict,
    ) -> BoundUnitPipeline | DeterministicUnitResult:
        self.ws = subject
        refresh_workspace(self)
        try:
            req = self._request_from_scope()
        except WorkspaceError as error:
            return DeterministicUnitResult("failed", error=str(error))

        task = self.add_task(
            "risk_revision",
            "workflow:risk_revision",
            unit.get("title") or f"Propose {req.year} risk assessment changes",
        )
        self.task_status(task, "running")
        target = RiskRevisionExecutorTarget(
            workspace=self.ws,
            run_id=self.run["id"],
            year=req.year,
            instruction=req.instruction,
        )
        not_seen_holder: dict[str, list[dict]] = {"units": []}
        scope_obj, in_scope_units, doc_intel = risk_universe_scope_with_intelligence(
            self.ws,
            year=req.year,
            instruction=req.instruction,
            document_ids=req.document_ids,
        )
        verified_excerpts = doc_intel.verified_excerpts_by_document()
        doc_dependencies = doc_intel.dependency_fingerprint()
        doc_blockers = doc_intel.blockers()

        def context_provider():
            manifest, bundle = resolve_context(
                self, self.context_resolver, capability, unit, scope_obj
            )
            missing = omitted_units(in_scope_units, manifest)
            not_seen_holder["units"] = missing
            if missing:
                self.warn(
                    f"Context budget supplied {len(in_scope_units) - len(missing)} of "
                    f"{len(in_scope_units)} in-scope units; {len(missing)} unit(s) were not seen."
                )
            return manifest, bundle

        def approval_provider(proposal: dict[str, Any]):
            projected = project_revision_proposal(
                self.ws,
                req.year,
                proposal,
                units_not_seen=not_seen_holder["units"],
            )
            # Store the enriched projection on the run so the UI can render the
            # full before -> after screen immediately.
            self.run.setdefault("risk_revision", {}).update({
                "year": req.year,
                "instruction": req.instruction,
                "document_ids": list(req.document_ids),
                "document_dependencies": doc_dependencies,
                **({"document_blockers": doc_blockers} if doc_blockers else {}),
                "preview": projected,
            })
            self.save()

            items: list[dict] = []
            for idx, drv in enumerate(projected["drivers"]):
                title = f"Driver: {drv.get('area') or 'Top-down driver'}"
                desc = str(drv.get("assessment") or drv.get("risk_factors") or "")
                items.append(
                    self.proposal_item(
                        title,
                        desc,
                        {"kind": "driver", "index": idx, "driver": drv},
                        {"driver_ref": drv.get("ref") or drv.get("id") or f"driver_{idx}"},
                    )
                )
            for uc in projected["unit_changes"]:
                b_rat = uc["before"]["final_rating"] or "—"
                a_rat = uc["after"]["final_rating"] or "—"
                b_score = uc["before"]["score"]
                a_score = uc["after"]["score"]
                title = f"{uc['name']} ({b_rat} → {a_rat})"
                move = f" · {uc['coverage_movement']}" if uc.get("coverage_movement") else ""
                desc = f"Score {b_score} → {a_score}{move}"
                items.append(
                    self.proposal_item(
                        title,
                        desc,
                        {"kind": "unit_change", "unit_id": uc["unit_id"], "unit_change": uc},
                        {
                            "before": uc["before"],
                            "after": uc["after"],
                            "coverage_movement": uc.get("coverage_movement"),
                        },
                    )
                )

            if not items:
                return {"summary": projected["summary"], "drivers": [], "unit_changes": []}

            accepted = self.request_approval("risk_revision", task, items)
            if not accepted:
                return None

            accepted_drivers: list[dict] = []
            accepted_units: list[dict] = []
            for item in accepted:
                spec = item.get("spec") or {}
                if spec.get("kind") == "driver" and isinstance(spec.get("driver"), dict):
                    accepted_drivers.append(spec["driver"])
                elif spec.get("kind") == "unit_change" and isinstance(spec.get("unit_change"), dict):
                    raw_uc = spec["unit_change"]
                    accepted_units.append({
                        "unit_id": raw_uc["unit_id"],
                        "driver_ref": raw_uc.get("driver_ref"),
                        "factor_changes": raw_uc.get("factor_changes") or [],
                        "rationale": raw_uc.get("rationale"),
                        "override": raw_uc.get("override"),
                        "override_justification": raw_uc.get("override_justification") or "",
                    })
            return {
                "summary": projected["summary"],
                "drivers": accepted_drivers,
                "unit_changes": accepted_units,
            }

        def on_committed(_stage, _unit, outcome) -> DeterministicUnitResult:
            self.ws = target.workspace
            self.task_status(task, "completed")
            output = dict(outcome.receipt.output) if outcome.receipt else {}
            self.run.setdefault("risk_revision", {}).update({
                "year": req.year,
                "instruction": req.instruction,
                "committed": output,
                "units_not_seen": not_seen_holder["units"],
            })
            self.save()
            refs = tuple(outcome.receipt.artifact_refs) if outcome.receipt else ()
            self.emit("workspace_changed", {"kind": "audit_plan", "year": req.year})
            return DeterministicUnitResult("succeeded", refs)

        expected = parent_hashes(self.ws, list(req.parent_refs))
        use_approval = self.run.get("mode", "permission") != "auto"

        return BoundUnitPipeline(
            request=UnitPipelineRequest(
                capability_id=capability.id,
                unit_id=unit["id"],
                worker_id=RISK_REVISION_WORKER_ID,
                executor_id=RISK_REVISION_EXECUTOR_ID,
                unit_input={
                    "kind": unit.get("kind"),
                    "year": req.year,
                    "run_key": req.run_key,
                    "instruction": req.instruction,
                    "document_ids": list(req.document_ids),
                    **(
                        {"verified_citation_excerpts": verified_excerpts}
                        if verified_excerpts
                        else {}
                    ),
                },
                activity={
                    "artifact_refs": list(req.parent_refs),
                    "task_id": task["id"],
                },
                expected_revision=self.ws.revision,
                expected_parents=expected,
                capability_definition_hash=workflow.capability_definition_hash(capability),
                approval_kind="risk_revision" if use_approval else None,
                proposal_reference=unit.get("proposal_sidecar"),
                receipt_reference=unit.get("receipt_sidecar"),
            ),
            context_provider=context_provider,
            context_identity_provider=lambda manifest: (
                self.context_resolver.execution_identity(capability, manifest)
            ),
            target=target,
            approval_provider=approval_provider if use_approval else None,
            readiness_provider=None,
            on_committed=on_committed,
        )

    def _finish_projection(
        self,
        subject: Workspace,
        _workflow_state: dict,
        stages: tuple[dict, ...],
    ) -> FinishProjection:
        self.ws = subject
        units = [u for s in stages for u in s.get("units") or []]
        failed = any(u.get("status") in {"failed", "blocked", "conflict"} for u in units)
        if failed:
            self.run["error"] = first_unit_error(stages, "Risk assessment revision failed.")
        refused = [
            reason
            for s in stages
            if s.get("status") == "blocked"
            for reason in (s.get("readiness_before") or {}).get("reasons") or []
        ]
        if refused and not self.run.get("error"):
            self.run["error"] = refused[0]

        info = self.run.get("risk_revision") or {}
        committed = info.get("committed") or {}
        units_updated = len(committed.get("units_updated") or [])
        drivers_applied = len(committed.get("drivers_applied") or [])
        summary = narration.summary_markdown(
            "Risk assessment revision",
            [
                ("Year", str(info.get("year") or "—")),
                ("Drivers applied", counted(drivers_applied, "driver")),
                ("Units updated", counted(units_updated, "unit")),
            ],
            "Accepted changes were committed to the assessment and logged in the change log.",
        )
        return FinishProjection(
            next_outcomes=tuple(dict.fromkeys(unsettled_capabilities(stages))),
            summary_markdown=summary,
            terminal_status=fold_terminal_status(stages, complete=not failed and not refused),
        )


def build_risk_capability_executions(
    adapter: RiskWorkflowExecution,
    executions: CapabilityExecutionRegistry | None = None,
) -> CapabilityExecutionRegistry:
    executions = executions or CapabilityExecutionRegistry()
    executions.register(
        CapabilityExecution(
            capability_id="risk.revised",
            implementation_hash=workflow.canonical_sha256(
                {
                    "capability": "risk.revised",
                    "worker": RISK_REVISION_WORKER_ID,
                    "executor": RISK_REVISION_EXECUTOR_ID,
                }
            ),
            pipeline_binder=adapter._bind_revision,
        )
    )
    return executions


def build_risk_workflow_runner(
    workspace: Workspace,
    run: dict,
    handle,
    *,
    runtime: RunRuntime | None = None,
    context_resolver: ContextResolver | None = None,
) -> WorkflowRunner:
    """Compose the domain-neutral scheduler with the risk-revision binding."""
    adapter = RiskWorkflowExecution(
        workspace, run, handle, runtime=runtime, context_resolver=context_resolver
    )
    unit_pipeline = UnitPipeline(
        runtime=adapter.runtime,
        gateway=adapter.model_gateway,
        workers=WORKERS,
        executors=EXECUTORS,
        sidecars=adapter.sidecars,
    )
    adapter.unit_pipeline = unit_pipeline
    executions = build_risk_capability_executions(adapter)
    scheduler = WorkflowRunner(
        subject=workspace,
        run=run,
        runtime=adapter.runtime,
        registry=RISK_ASSESSMENT_REGISTRY,
        executions=executions,
        unit_pipeline=unit_pipeline,
        refresh_subject=lambda: refresh_workspace(adapter),
        refresh_limits=lambda _subject: adapter._refresh_dynamic_limits(),
        dependency_policy=lambda *_args: False,
        milestone_projector=None,
        finish_evaluator=adapter._finish_projection,
    )
    adapter.scheduler = scheduler
    scheduler.execution_adapter = adapter
    return scheduler


__all__ = [
    "RiskWorkflowExecution",
    "build_risk_capability_executions",
    "build_risk_workflow_runner",
]
