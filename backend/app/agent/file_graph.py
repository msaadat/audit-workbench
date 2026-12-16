"""Make a file current (framework chunk 4e).

A request can name a *file* — the memorandum, the risk and control matrix, the
findings register, the report, a requirement register — instead of the
capabilities that write it. This module turns file ids into a plan the
scheduler already knows how to run:

- **which outcomes** write the file: every lifecycle writer of its kind
  (``file_types.writers``) that its workflow registers, in graph order. A
  revision (``planning.rcm_revised``) is not among them: it rewrites a file to
  an instruction, which "bring it up to date" does not carry.
- **what the run carries**: ``current_files`` in its context, which tells
  ``workflow.materialize`` to plan from the file backwards and stop at what is
  satisfied, so a file that meets a need however it was made — imported, or
  written by hand — is left alone with everything behind it; and
  ``excluded_outcomes``, the producers of criteria files the engagement
  declared it does not use (``criteria.declared_sources``), so a checklist
  engagement asked for its report never drafts a matrix.

What "current" means is not decided here. It is each capability's readiness,
which already tests its own output and the stamped parents it was made from
(``artifact_currency``); this only chooses where the walk starts and what it may
not enter.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field

from .. import artifact_kinds, criteria, engagement_files, file_types, rcm_files, requirement_registers
from ..workspaces import Workspace, WorkspaceError
from . import capabilities as audit_capabilities
from . import routing, workflow
from .workflows import audit as audit_workflow
from .workflows import documents as documents_workflow

FILE_PREFIX = "file:"

#: Files of one kind that its writers would overshoot: the planning object is
#: three files, and asking for the memorandum is not asking for the cycle.
_FILE_OUTCOMES: dict[str, tuple[str, ...]] = {
    "planning.context": ("planning.context_ready",),
    "planning.apm": ("planning.apm_ready",),
}

#: Kinds a person brings in; nothing in a workflow writes them.
_INPUT_KINDS = frozenset({"table", "skill"})


@dataclass(frozen=True)
class FilePlan:
    """What bringing some files up to date asks of one workflow."""

    workflow: str
    outcomes: tuple[str, ...]
    #: Run context: ``current_files``, and whatever narrows the workflow to
    #: these files (a register's assessment, a document).
    context: dict = field(default_factory=dict)
    target_refs: tuple[str, ...] = ()
    #: Files named that nothing in a workflow brings up to date, and why.
    notes: tuple[str, ...] = ()


def file_id_of(value: object) -> str:
    text = str(value or "").strip()
    return text[len(FILE_PREFIX):] if text.startswith(FILE_PREFIX) else text


def _kind_of(file_id: str) -> tuple[str, str]:
    kind, separator, instance = file_id.partition(".")
    if separator and artifact_kinds.is_registered(kind) and kind != engagement_files.FILE_KIND:
        return kind, instance
    if file_id.startswith("FILE-"):
        return engagement_files.FILE_KIND, file_id
    raise WorkspaceError(f"'{file_id}' is not a file of this engagement.")


def lifecycle_outcomes() -> frozenset[str]:
    """Every capability a full audit can schedule: the writers a "make it
    current" request may use. Revisions and assessments are asked for by
    name, with an instruction, and are not in it."""

    return frozenset(audit_capabilities.AUDIT_REGISTRY.closure(audit_capabilities.FULL_AUDIT_OUTCOMES))


def writers_of(kind: str) -> tuple[str, ...]:
    """The audit capabilities that bring a kind's file up to date, in graph order."""

    if kind not in file_types.FILE_TYPE_BY_KIND:
        return ()
    lifecycle = lifecycle_outcomes()
    wanted = {capability for capability in file_types.writers(kind) if capability in lifecycle}
    order = audit_capabilities.AUDIT_REGISTRY.closure(sorted(wanted))
    return tuple(capability for capability in order if capability in wanted)


def _register_plan(workspace: Workspace, register_id: str) -> FilePlan | str:
    record = requirement_registers.find(workspace, register_id)
    if record is None:
        raise WorkspaceError(f"Requirement register '{register_id}' was not found.")
    gaps = requirement_registers.gap_columns(record)
    scoped = requirement_registers.scope_column(record) is not None
    if not gaps and not scoped:
        return (
            f"'{record.get('title')}' is filled by hand: nothing in a workflow brings "
            "it up to date."
        )
    if len(gaps) > 1:
        raise WorkspaceError(
            f"'{record.get('title')}' has {len(gaps)} gap assessments; bring each up "
            "to date from the register's page."
        )
    outcomes: list[str] = []
    context: dict = {"register_id": record["id"]}
    if gaps:
        targets = list((gaps[0].get("assessment") or {}).get("target_document_ids") or [])
        source = str((record.get("source") or {}).get("document_id") or "")
        outcomes.append("documents.requirements_mapped")
        context.update({
            "target_document_ids": targets,
            "document_ids": [*([source] if source else []), *targets],
            **({"source_document_id": source} if source else {}),
        })
    if scoped:
        # Scoped again under the instruction its scope column records.
        outcomes.append("documents.checklist_scoped")
    return FilePlan(
        documents_workflow.WORKFLOW_ID,
        tuple(outcomes),
        context,
        (f"requirement_register:{record['id']}",),
    )


def _one(workspace: Workspace, file_id: str) -> FilePlan | str:
    kind, instance = _kind_of(file_id)
    if kind == engagement_files.FILE_KIND:
        return f"{file_id} is a skill's output: run the skill again to rewrite it."
    if kind in _INPUT_KINDS:
        return f"{file_id} is brought in, not produced: import it again to replace it."
    if kind == requirement_registers.KIND:
        return _register_plan(workspace, instance)
    if kind == rcm_files.KIND and instance != rcm_files.DEFAULT:
        if not rcm_files.exists(workspace, instance):
            raise WorkspaceError(f"'{file_id}' is not a file of this engagement.")
        # A drafted matrix is drafted with the rest (framework 4f): its cycle
        # and its rows are units of the same capabilities as the default's.
        if rcm_files.is_drafted(workspace, instance):
            return FilePlan(audit_workflow.WORKFLOW_ID, ("planning.rcm_ready",))
        return (
            f"'{rcm_files.title_of(workspace, instance)}' is imported or written by "
            "hand: nothing in a workflow drafts it."
        )
    if kind == "document":
        return FilePlan(
            documents_workflow.WORKFLOW_ID,
            audit_capabilities.document_analysis_outcomes(workspace.kind),
            {"document_ids": [instance]},
            (f"document:{instance}",),
        )
    outcomes = _FILE_OUTCOMES.get(file_id) or writers_of(kind)
    if not outcomes:
        return f"Nothing in the audit workflow writes {file_id}."
    return FilePlan(audit_workflow.WORKFLOW_ID, tuple(outcomes))


def plan(workspace: Workspace, file_ids: Iterable[object]) -> FilePlan:
    """The outcomes, context and refs that bring these files up to date.

    The files must share a workflow, because a run has one. A file nothing
    produces is reported in ``notes`` rather than refused, so "make the report
    and the imported matrix current" runs the report and says why the matrix
    was left as it is.
    """

    ids = list(dict.fromkeys(file_id_of(value) for value in file_ids if file_id_of(value)))
    if not ids:
        raise WorkspaceError("Name at least one file to bring up to date.")
    plans: list[FilePlan] = []
    notes: list[str] = []
    for file_id in ids:
        result = _one(workspace, file_id)
        if isinstance(result, str):
            notes.append(result)
        else:
            plans.append(result)
    workflows = {item.workflow for item in plans}
    if len(workflows) > 1:
        raise WorkspaceError(
            "These files are brought up to date by different workflows; name them one "
            "workflow at a time."
        )
    if not plans:
        return FilePlan("", (), {"current_files": ids}, (), tuple(notes))
    workflow_id = workflows.pop()
    outcomes = tuple(dict.fromkeys(outcome for item in plans for outcome in item.outcomes))
    context: dict = {}
    for item in plans:
        for key, value in item.context.items():
            if isinstance(value, list):
                context[key] = list(dict.fromkeys([*context.get(key, []), *value]))
            else:
                context.setdefault(key, value)
    context["current_files"] = ids
    if workflow_id == audit_workflow.WORKFLOW_ID:
        excluded = excluded_outcomes(workspace)
        if excluded:
            context["excluded_outcomes"] = sorted(excluded - set(outcomes))
    refs = tuple(dict.fromkeys(ref for item in plans for ref in item.target_refs))
    return FilePlan(workflow_id, outcomes, context, refs, tuple(notes))


def excluded_outcomes(workspace: Workspace) -> frozenset[str]:
    """Producers of criteria files the engagement declared it does not use.

    Only a declaration excludes anything: an engagement that declared nothing
    may be part-way to a matrix it has not drafted yet, and is planned as a
    controls audit, as it always was. A kind is excluded when no declared
    source is of it, and its file's members go with it: the RCM file holds the
    cycle and its rulesets, so a checklist engagement drafts no cycle either.
    """

    declared = criteria.declared_sources(workspace)
    if not declared:
        return frozenset()
    used = {source.partition(".")[0] for source in declared}
    excluded: set[str] = set()
    for kind in file_types.providers("criteria"):
        if kind in used:
            continue
        kinds = {kind} | {
            member
            for member, mode in artifact_kinds.FILE_MODES.items()
            if mode.mode == "member" and mode.of == kind
        }
        for each in kinds:
            if each in file_types.FILE_TYPE_BY_KIND:
                excluded.update(file_types.writers(each))
    registered = {capability.id for capability in audit_capabilities.AUDIT_REGISTRY.all()}
    return frozenset(excluded & registered)


def describe(plan_: FilePlan) -> dict:
    return {
        "workflow": plan_.workflow,
        "outcomes": list(plan_.outcomes),
        "target_refs": list(plan_.target_refs),
        "notes": list(plan_.notes),
        "excluded_outcomes": list(plan_.context.get("excluded_outcomes") or []),
    }


def command(plan_: FilePlan, *, force: bool = False, source: str = "tab_button") -> dict:
    """The command a run of this plan starts with; its context is ``plan_.context``."""

    names = ", ".join(plan_.context.get("current_files") or [])
    return {
        "source": source,
        "text": f"Bring {names} up to date.",
        "requested_outcomes": list(plan_.outcomes),
        "target_refs": list(plan_.target_refs) or ["workspace:current"],
        "generation_mode": "force" if force else "reuse_existing",
    }


def preview(workspace: Workspace, plan_: FilePlan, *, mode: str = "auto", force: bool = False) -> dict:
    """What a run of this plan would schedule, as the run itself would scope it."""

    payload = describe(plan_)
    if not plan_.outcomes:
        return {**payload, "stages": [], "reused": []}
    command_ = command(plan_, force=force)
    definition_id, scope = routing.resolution_scope(
        workspace,
        {"mode": mode, "context": dict(plan_.context), "command": command_},
        {
            "workflow_definition": plan_.workflow,
            "requested_outcomes": command_["requested_outcomes"],
            "target_refs": command_["target_refs"],
            "generation_mode": command_["generation_mode"],
        },
    )
    from .. import doc_tests as doc_test_service

    registry = audit_capabilities.REGISTRY_BY_WORKFLOW[definition_id]
    with doc_test_service.request_cache_scope():
        result = workflow.materialize(
            registry,
            workspace,
            command_["requested_outcomes"],
            scope,
            generation_mode=command_["generation_mode"],
        )
    return {
        **payload,
        "stages": [
            {
                "capability": stage["capability"],
                "title": stage["title"],
                "units": len(stage.get("units") or []),
                "scheduled_because": stage.get("scheduled_because"),
            }
            for stage in result.stages
        ],
        "reused": list(result.reused_details),
    }
