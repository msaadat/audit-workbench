"""Skill-run composition of the domain-neutral capability scheduler.

Framework slices S2–S4. One capability, ``skills.ran``, whose unit is
bound by kind:

- ``skill_single`` — a bounded model turn through the unit pipeline: the
  registered ``skills.single`` worker, the declared ``skills.single`` context,
  and the ``skills.output`` executor. The skill's instructions, schema and
  version ride in the unit input, so they are part of the proposal's identity;
  a crash after the proposal is persisted resumes without re-billing.
- ``skill_script`` — the skill's Polars code run through :func:`sandbox.run`
  over the named tables, with no model call, committed through the same
  executor with :meth:`UnitPipeline.commit_local`, which gives a local
  proposal the model path's durability: persisted before the commit,
  reconciled rather than repeated, and receipted.
- ``skill_notes`` — one document of an ``over_notes`` skill: its section
  notes, filtered to the fields the skill names, reduced in one bounded turn
  by the registered ``skills.over_notes`` worker under the declared
  ``skills.over_notes`` context. One unit and one file per document.

Either way the output is a free file whose provenance names the skill version,
the inputs and the run.
"""

from __future__ import annotations

import threading

from .. import free_files, sandbox, skills as skill_store
from ..text import counted
from ..workspace_transactions import parent_hashes
from ..workspaces import Workspace, WorkspaceError
from . import narration, workflow
from .base import BaseRunner
from .capabilities import SKILLS_REGISTRY
from .capabilities.skills import SkillRunRequest, resolve_run
from .context import ContextResolver
from .context.skill_coverage import (
    document_coverage,
    notes_coverage,
    supplied_page,
    supplied_section,
)
from .context.skill_scope import note_sections, skill_documents, skill_notes_scope, skill_scope
from .executors import EXECUTORS
from .executors.skills import SKILL_OUTPUT_EXECUTOR_ID, SkillOutputExecutorTarget
from .execution_support import refresh_workspace, resolve_context, workflow_scope
from .runtime import (
    BoundUnitPipeline,
    CapabilityExecution,
    CapabilityExecutionRegistry,
    DeterministicUnitResult,
    FinishProjection,
    RunRuntime,
    UnitPipeline,
    UnitPipelineConflict,
    UnitPipelineRequest,
    UnitSidecarStore,
    WorkflowRunner,
    first_unit_error,
    fold_terminal_status,
    unsettled_capabilities,
)
from .workers import WORKERS
from .workers.skills import SKILL_NOTES_WORKER_ID, SKILL_SINGLE_WORKER_ID

#: The model budget of a skill run: one turn and its one repair, with room.
SKILL_MODEL_TURNS = 4


class SkillWorkflowExecution(BaseRunner):
    """The ``skills.ran`` binding and the run's closing projection."""

    stage_titles = {"skill_run": "Skill run"}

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
        # An over_notes run is one turn per document; every other run is one.
        try:
            units = len(resolve_run(self.ws, workflow_scope(self.run)).units)
        except WorkspaceError:
            units = 1
        turns = SKILL_MODEL_TURNS * max(1, units)
        self.update_limits(
            {
                "max_model_turns": turns,
                # The preset's own ceiling is 100k characters; a turn and its
                # repair at that size, with the frame and schema around them.
                "max_estimated_prompt_tokens": turns * 40_000,
                "max_completion_tokens": turns * 8_000,
            },
            grow_only=True,
        )

    # ------------------------------------------------------------ the unit
    def _request_for(self, unit: dict) -> SkillRunRequest:
        request = resolve_run(self.ws, workflow_scope(self.run))
        if request.unit(unit["id"]) is None:
            # The skill, an input or the instruction moved between expansion
            # and binding: this unit no longer answers the question the run
            # was asked, and running it would file an answer to another.
            raise WorkspaceError(
                "The skill or its inputs changed after the run was planned; run it again."
            )
        return request

    def _target(self, request: SkillRunRequest, unit_id: str | None = None) -> SkillOutputExecutorTarget:
        unit = request.unit(unit_id) if unit_id else None
        if unit is not None and unit.document_id:
            # One document of an over_notes run: its own key, its own file.
            return SkillOutputExecutorTarget(
                self.ws,
                self.run["id"],
                unit.run_key,
                request.skill["mode"],
                {**request.skill, "title": _document_title(self.ws, request, unit.document_id)},
                unit.parent_refs[1:],
            )
        return SkillOutputExecutorTarget(
            self.ws,
            self.run["id"],
            request.run_key,
            request.skill["mode"],
            {**request.skill, "title": _title(request)},
            request.input_refs,
        )

    def _expected_parents(self, request: SkillRunRequest, unit_id: str | None = None) -> dict[str, str]:
        unit = request.unit(unit_id) if unit_id else None
        refs = unit.parent_refs if unit is not None else request.parent_refs
        return parent_hashes(self.ws, list(refs))

    def _bind_run(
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
            request = self._request_for(unit)
        except WorkspaceError as error:
            return DeterministicUnitResult("failed", error=str(error))
        task = self.add_task("skill_run", "workflow:skill_run", unit.get("title") or "Skill run")
        if unit["kind"] == "skill_script":
            return self._run_script(capability, unit, request, task)
        if unit["kind"] == "skill_notes":
            return self._bind_notes(capability, unit, request, task)
        return self._bind_single(capability, unit, request, task)

    def _bind_notes(self, capability, unit, request: SkillRunRequest, task) -> BoundUnitPipeline:
        """One document of an ``over_notes`` run: its section notes, filtered
        to the skill's fields, reduced in one turn."""

        definition = skill_store.load_skill(
            self.ws,
            request.skill["name"],
            scope=request.skill["scope"],
            version=request.skill["version"],
        )
        skill_unit = request.unit(unit["id"])
        assert skill_unit is not None and skill_unit.document_id
        target = self._target(request, unit["id"])
        self.task_status(task, "running")
        sections = note_sections(self.ws, skill_unit.document_id, definition["note_fields"])
        held = {
            "id": skill_unit.document_id,
            "title": sections[0]["title"] if sections else skill_unit.document_id,
            "sections": [
                {"section": item["section"], "pages": item["pages"]} for item in sections
            ],
        }
        target.citations = {
            citation["id"]: {
                "document_id": skill_unit.document_id,
                "section": item["heading"],
                "page": citation["page"],
                "excerpt": citation["excerpt"],
            }
            for item in sections
            for citation in item["citations"]
        }

        def context_provider():
            manifest, bundle = resolve_context(
                self,
                self.context_resolver,
                capability,
                unit,
                skill_notes_scope(sections, instruction=request.instruction),
            )
            given = [
                found[1]
                for found in (
                    supplied_section(selection.source_ref)
                    for selection in manifest.selections
                    if selection.source_id == "notes"
                )
                if found is not None
            ]
            coverage = notes_coverage(held, given)
            target.coverage = [coverage]
            if not coverage["complete"]:
                self.warn(
                    f"Skill '{definition['name']}': {coverage['sections_supplied']} of "
                    f"{coverage['sections_held']} sections of '{coverage['title']}' "
                    f"fitted the run's budget; sections {coverage['sections_withheld']} "
                    "were not read, and the output records this."
                )
            return manifest, bundle

        def on_committed(_stage, _unit, outcome) -> DeterministicUnitResult:
            self.ws = target.workspace
            self.task_status(task, "completed")
            refs = tuple(outcome.receipt.artifact_refs) if outcome.receipt else ()
            self.emit("workspace_changed", {"kind": "file", "action": "skill_output"})
            return DeterministicUnitResult("succeeded", refs)

        return BoundUnitPipeline(
            request=UnitPipelineRequest(
                capability_id=capability.id,
                unit_id=unit["id"],
                worker_id=SKILL_NOTES_WORKER_ID,
                executor_id=SKILL_OUTPUT_EXECUTOR_ID,
                unit_input={
                    "kind": unit.get("kind"),
                    "run_key": skill_unit.run_key,
                    "document": held,
                    "skill": {
                        "name": definition["name"],
                        "version": definition["version"],
                        "instructions": definition["instructions"],
                        "schema": definition["schema"],
                        "output_kind": definition["output_kind"],
                        "note_fields": definition["note_fields"],
                    },
                },
                activity={
                    "artifact_refs": list(skill_unit.parent_refs),
                    "task_id": task["id"],
                },
                expected_revision=self.ws.revision,
                expected_parents=self._expected_parents(request, unit["id"]),
                capability_definition_hash=workflow.capability_definition_hash(capability),
                approval_kind=None,
                proposal_reference=unit.get("proposal_sidecar"),
                receipt_reference=unit.get("receipt_sidecar"),
            ),
            context_provider=context_provider,
            context_identity_provider=lambda manifest: (
                self.context_resolver.execution_identity(capability, manifest)
            ),
            target=target,
            approval_provider=None,
            readiness_provider=None,
            on_committed=on_committed,
        )

    def _bind_single(self, capability, unit, request: SkillRunRequest, task) -> BoundUnitPipeline:
        definition = skill_store.load_skill(
            self.ws,
            request.skill["name"],
            scope=request.skill["scope"],
            version=request.skill["version"],
        )
        target = self._target(request)
        self.task_status(task, "running")
        # The pages each named document holds, before any budget: the worker
        # states against it which pages were not supplied, and the filed
        # output records the same coverage.
        documents = skill_documents(self.ws, request.input_refs)

        def context_provider():
            manifest, bundle = resolve_context(
                self,
                self.context_resolver,
                capability,
                unit,
                skill_scope(self.ws, request.input_refs, instruction=request.instruction),
            )
            supplied = [
                page
                for page in (
                    supplied_page(selection.source_ref)
                    for selection in manifest.selections
                    if selection.source_id == "documents"
                )
                if page is not None
            ]
            target.coverage = document_coverage(documents, supplied)
            for item in target.coverage:
                if not item["complete"]:
                    self.warn(
                        f"Skill '{definition['name']}': {item['pages_supplied']} of "
                        f"{item['pages_held']} pages of '{item['title']}' fitted the "
                        f"run's budget; pages {item['pages_withheld']} were not read, "
                        "and the output records this."
                    )
            return manifest, bundle

        def on_committed(_stage, _unit, outcome) -> DeterministicUnitResult:
            self.ws = target.workspace
            self.task_status(task, "completed")
            refs = tuple(outcome.receipt.artifact_refs) if outcome.receipt else ()
            self.emit("workspace_changed", {"kind": "file", "action": "skill_output"})
            return DeterministicUnitResult("succeeded", refs)

        return BoundUnitPipeline(
            request=UnitPipelineRequest(
                capability_id=capability.id,
                unit_id=unit["id"],
                worker_id=SKILL_SINGLE_WORKER_ID,
                executor_id=SKILL_OUTPUT_EXECUTOR_ID,
                unit_input={
                    "kind": unit.get("kind"),
                    "run_key": request.run_key,
                    "documents": documents,
                    "skill": {
                        "name": definition["name"],
                        "version": definition["version"],
                        "instructions": definition["instructions"],
                        "schema": definition["schema"],
                        "output_kind": definition["output_kind"],
                    },
                },
                activity={
                    "artifact_refs": list(request.parent_refs),
                    "task_id": task["id"],
                },
                expected_revision=self.ws.revision,
                expected_parents=self._expected_parents(request),
                capability_definition_hash=workflow.capability_definition_hash(capability),
                # A skill's output is a new free file, not an artifact the
                # auditor pre-approves; it is a draft until someone signs it.
                approval_kind=None,
                proposal_reference=unit.get("proposal_sidecar"),
                receipt_reference=unit.get("receipt_sidecar"),
            ),
            context_provider=context_provider,
            context_identity_provider=lambda manifest: (
                self.context_resolver.execution_identity(capability, manifest)
            ),
            target=target,
            approval_provider=None,
            readiness_provider=None,
            on_committed=on_committed,
        )

    def _run_script(self, capability, unit, request: SkillRunRequest, task) -> DeterministicUnitResult:
        definition = skill_store.load_skill(
            self.ws,
            request.skill["name"],
            scope=request.skill["scope"],
            version=request.skill["version"],
        )
        tables = [ref.split(":", 1)[1] for ref in request.input_refs]
        self.task_status(task, "running")
        try:
            frames = {name: self.ws.get_frame(name) for name in tables}
            # Isolated: a background run must not let a runaway script wedge
            # the workspace's one worker thread.
            frame, _stdout = sandbox.run(definition["script"], frames, isolated=True)
        except (sandbox.SandboxError, WorkspaceError) as error:
            self.task_status(task, "failed")
            return DeterministicUnitResult("failed", error=f"script.py: {error}")
        assert self.unit_pipeline is not None
        target = self._target(request)
        pipeline_request = UnitPipelineRequest(
            capability_id=capability.id,
            unit_id=unit["id"],
            worker_id="skills.script",
            executor_id=SKILL_OUTPUT_EXECUTOR_ID,
            unit_input={"kind": unit.get("kind"), "run_key": request.run_key},
            activity={"artifact_refs": list(request.parent_refs), "task_id": task["id"]},
            expected_revision=self.ws.revision,
            expected_parents=self._expected_parents(request),
            capability_definition_hash=workflow.capability_definition_hash(capability),
        )

        def record(field: str):
            def persist(reference) -> None:
                unit[field] = dict(reference)
                self.save()

            return persist

        try:
            outcome = self.unit_pipeline.commit_local(
                pipeline_request,
                proposal={"table": free_files.table_content(frame)},
                target=target,
                on_proposal_persisted=record("proposal_sidecar"),
                on_receipt_persisted=record("receipt_sidecar"),
            )
        except UnitPipelineConflict as error:
            self.task_status(task, "failed")
            return DeterministicUnitResult("conflict", error=str(error))
        except WorkspaceError as error:
            self.task_status(task, "failed")
            return DeterministicUnitResult("failed", error=str(error))
        self.ws = target.workspace
        self.task_status(task, "completed")
        self.emit("workspace_changed", {"kind": "file", "action": "skill_output"})
        refs = tuple(outcome.receipt.artifact_refs) if outcome.receipt else ()
        return DeterministicUnitResult("succeeded", refs)

    # ---------------------------------------------------------------- finish
    def _finish_projection(
        self,
        subject: Workspace,
        _workflow_state: dict,
        stages: tuple[dict, ...],
    ) -> FinishProjection:
        self.ws = subject
        units = [unit for stage in stages for unit in stage.get("units") or []]
        failed = sum(unit.get("status") in {"failed", "conflict"} for unit in units)
        if failed:
            self.run["error"] = first_unit_error(stages, "The skill run failed.")
        # A refused request — no such skill, inputs it does not read — expands
        # no unit, and a run with no unit folds as complete. It is not: say why.
        refused = [
            reason
            for stage in stages
            if stage.get("status") == "blocked"
            for reason in (stage.get("readiness_before") or {}).get("reasons") or []
        ]
        if refused:
            self.run["error"] = refused[0]
        try:
            request = resolve_run(subject, workflow_scope(self.run))
        except WorkspaceError:
            request = None
        committed_ids = [
            str(ref).split(":", 1)[1]
            for unit in units
            for ref in unit.get("artifact_refs") or []
            if str(ref).startswith("file:")
        ]
        keys = {unit.run_key for unit in request.units} if request is not None else set()
        files = (
            [item for item in subject.files if item.get("id") in committed_ids]
            if committed_ids
            else [item for item in subject.files if item.get("run_key") in keys]
        )
        filed = files[0] if files else None
        skill_name = (
            (filed.get("skill") or {}).get("name")
            if filed
            else (request.skill if request else {}).get("name")
        )
        self.run["skill_run"] = {
            "skill": skill_name,
            "file_id": (filed or {}).get("id"),
            **({"file_ids": [item["id"] for item in files]} if len(files) > 1 else {}),
            "reused": bool(filed) and not units,
        }
        summary = narration.summary_markdown(
            "Skill run",
            [
                ("Skill", (skill_name or "—")),
                ("Inputs", counted(len(request.input_refs), "input") if request else "—"),
                (
                    "Output",
                    "; ".join(str(item.get("title") or "") for item in files) or "none",
                ),
            ],
            (
                "Answered from the file this skill already wrote for these inputs."
                if filed and not units
                else "The output is a draft file until someone reviews it."
            ),
        )
        return FinishProjection(
            next_outcomes=tuple(dict.fromkeys(unsettled_capabilities(stages))),
            summary_markdown=summary,
            terminal_status=fold_terminal_status(stages, complete=not refused),
        )


def _document_title(workspace: Workspace, request: SkillRunRequest, document_id: str) -> str:
    from .. import documents

    document = next(
        (item for item in workspace.documents if str(item.get("id")) == document_id), None
    )
    return f"{request.skill['name']} — {documents.prose_name(workspace, document, document_id)}"


def _title(request: SkillRunRequest) -> str:
    inputs = ", ".join(ref.split(":", 1)[-1] for ref in request.input_refs[:3])
    more = len(request.input_refs) - 3
    suffix = f" +{more}" if more > 0 else ""
    return f"{request.skill['name']}" + (f" — {inputs}{suffix}" if inputs else "")


def build_skill_capability_executions(
    adapter: SkillWorkflowExecution,
    executions: CapabilityExecutionRegistry | None = None,
) -> CapabilityExecutionRegistry:
    executions = executions or CapabilityExecutionRegistry()
    executions.register(
        CapabilityExecution(
            capability_id="skills.ran",
            implementation_hash=workflow.canonical_sha256(
                {
                    "capability": "skills.ran",
                    "worker": SKILL_SINGLE_WORKER_ID,
                    "notes_worker": SKILL_NOTES_WORKER_ID,
                    "executor": SKILL_OUTPUT_EXECUTOR_ID,
                    "deterministic": "skills.script",
                }
            ),
            pipeline_binder=adapter._bind_run,
        )
    )
    return executions


def build_skills_workflow_runner(
    workspace: Workspace,
    run: dict,
    handle,
    *,
    runtime: RunRuntime | None = None,
    context_resolver: ContextResolver | None = None,
) -> WorkflowRunner:
    """Compose the domain-neutral scheduler with the skill-run binding."""

    adapter = SkillWorkflowExecution(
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
    executions = build_skill_capability_executions(adapter)
    scheduler = WorkflowRunner(
        subject=workspace,
        run=run,
        runtime=adapter.runtime,
        registry=SKILLS_REGISTRY,
        executions=executions,
        unit_pipeline=unit_pipeline,
        refresh_subject=lambda: refresh_workspace(adapter),
        refresh_limits=lambda _subject: adapter._refresh_dynamic_limits(),
        dependency_policy=lambda *_args: False,
        # One stage, one file: the closing summary says what it produced.
        milestone_projector=None,
        finish_evaluator=adapter._finish_projection,
    )
    adapter.scheduler = scheduler
    scheduler.execution_adapter = adapter
    return scheduler


__all__ = [
    "SkillWorkflowExecution",
    "build_skill_capability_executions",
    "build_skills_workflow_runner",
]
