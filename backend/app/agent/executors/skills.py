"""The executor every skill run commits through: its output, as a free file.

Framework slices S2 and S3. A ``single`` skill's validated answer and a
``script`` skill's result frame both land the same way — one record in the
``Files`` collection, stamped with the skill version that produced it, the
inputs it read and the file model's provenance block. The commit is guarded on
the hashes of those inputs and of the skill itself, so an input or the skill
moving under a run is a conflict rather than an output stamped against what it
did not read.

The file id is derived from the run key (skill version, inputs, instruction),
so a repeated commit replaces the same file rather than adding a second, and an
interrupted one is recognised by the proposal hash its stamp carries.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass, field

from ... import artifact_provenance, free_files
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

SKILL_OUTPUT_EXECUTOR_ID = "skills.output"
MODES = ("single", "script", "over_notes")


def skill_file_id(run_key: str) -> str:
    """The stable id of the file one run key produces."""

    return "FILE-" + hashlib.sha1(str(run_key).encode("utf-8")).hexdigest()[:10].upper()


@dataclass
class SkillOutputExecutorTarget:
    """Mutable target for one skill run's output commit."""

    workspace: Workspace
    run_id: str
    run_key: str
    mode: str
    #: ``name``, ``scope``, ``version``, ``output_kind`` and ``title``.
    skill: Mapping[str, object]
    input_refs: tuple[str, ...] = field(default_factory=tuple)
    #: Per named document, how many of its pages the run was given; set when
    #: the context is resolved, before the commit. Empty for a run that named
    #: no document.
    coverage: list[dict] = field(default_factory=list)
    #: For an ``over_notes`` run, every citation its notes offered, by id
    #: (``s3.c1`` → page and passage); the filed output keeps the ones its
    #: answer cites, so a reader can follow each back to the document.
    citations: dict[str, dict] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.workspace, Workspace):
            raise ValueError("Skill output target requires a Workspace.")
        for name in ("run_id", "run_key"):
            if not str(getattr(self, name) or "").strip():
                raise ValueError(f"Skill output target requires a {name}.")
        if self.mode not in MODES:
            raise ValueError(f"Skill output target mode must be one of {MODES}.")
        if not str((self.skill or {}).get("version") or ""):
            raise ValueError("Skill output target requires the skill's version.")
        self.input_refs = tuple(str(ref) for ref in self.input_refs)


def _validated(request: ExecutorRequest, raw_target: object) -> SkillOutputExecutorTarget:
    if not isinstance(raw_target, SkillOutputExecutorTarget):
        raise WorkspaceError("The skill output executor requires a SkillOutputExecutorTarget.")
    if not request.proposal:
        raise WorkspaceError("The accepted skill output is empty.")
    return raw_target


def _plain(value: object) -> object:
    """The proposal as plain JSON: a request hands it over frozen."""

    if isinstance(value, Mapping):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return value


def _content(target: SkillOutputExecutorTarget, proposal: Mapping) -> tuple[str, object]:
    plain = _plain(proposal)
    if target.mode == "script":
        table = plain.get("table")
        if not isinstance(table, dict) or "columns" not in table:
            raise WorkspaceError("A script skill's output must be a table.")
        return "table", table
    return "json", plain


def _cited(content: object, offered: Mapping[str, Mapping]) -> dict[str, dict]:
    """The offered citations an answer names, in the order it first names them."""

    if not offered:
        return {}
    import json
    import re

    text = json.dumps(content, ensure_ascii=False)
    found: dict[str, dict] = {}
    for match in re.finditer(r"\[(s\d+\.[A-Za-z0-9_-]+)\]", text):
        key = match.group(1)
        if key in offered and key not in found:
            found[key] = dict(offered[key])
    return found


def _result(request: ExecutorRequest, workspace: Workspace, *, revision_before: int, item: Mapping) -> ExecutorResult:
    refs = [f"file:{item['id']}"]
    return ExecutorResult(
        executor_id=request.executor_id,
        capability_id=request.capability_id,
        unit_id=request.unit_id,
        workspace_revision_before=revision_before,
        workspace_revision_after=workspace.revision,
        artifact_refs=refs,
        applied_parents=dict(request.expected_parents),
        postcondition_hashes=parent_hashes(workspace, refs),
        output={"status": "ok", "id": str(item["id"]), "title": str(item.get("title") or "")},
    )


def execute_skill_output(request: ExecutorRequest, raw_target: object) -> ExecutorResult:
    """Write the run's output as a free file under the inputs' guard."""

    target = _validated(request, raw_target)
    content_type, content = _content(target, request.proposal)
    state: dict[str, int] = {}

    def commit(fresh: Workspace) -> dict:
        state["revision_before"] = fresh.revision
        file_id = skill_file_id(target.run_key)
        record = free_files.build(
            title=str(target.skill.get("title") or target.skill.get("name") or "Skill output"),
            content=content,
            content_type=content_type,
            output_kind=str(target.skill.get("output_kind") or "generic"),
            skill={
                key: target.skill.get(key)
                for key in ("name", "scope", "version", "mode")
            },
            input_refs=list(target.input_refs),
            coverage=list(target.coverage),
            provenance=artifact_provenance.stamp(request, run_id=target.run_id),
            file_id=file_id,
        )
        record["run_key"] = target.run_key
        cited = _cited(content, target.citations)
        if cited:
            record["citations"] = cited
        existing = next((item for item in fresh.files if item.get("id") == file_id), None)
        if existing is not None:
            # The same question asked again: the answer replaces the last one
            # rather than standing beside it.
            record["created"] = existing.get("created") or record["created"]
            # A sign-off stays with the file: the same answer again is still
            # signed off, and a different one reads as changed since.
            if existing.get("sign_off"):
                record["sign_off"] = existing["sign_off"]
            existing.clear()
            existing.update(record)
            fresh.save()
            return existing
        return free_files.add(fresh, record)

    committed = mutate(target.workspace, commit, expected_parents=request.expected_parents)
    target.workspace = committed.workspace
    return _result(
        request,
        committed.workspace,
        revision_before=state["revision_before"],
        item=committed.value,
    )


def reconcile_skill_output(
    request: ExecutorRequest,
    raw_target: object,
) -> ExecutorReconciliation:
    """Classify an interrupted commit without changing anything.

    Writing a file changes none of the guarded inputs, so parent equality
    cannot prove the commit never ran. The file's stamp can: the proposal
    hash it carries is this request's exactly when this commit landed.
    """

    target = _validated(request, raw_target)
    current = Workspace(target.workspace.root)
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
    existing = next(
        (item for item in current.files if item.get("id") == skill_file_id(target.run_key)),
        None,
    )
    stamped = ((existing or {}).get("provenance") or {}).get("produced_by") or {}
    if existing is None or stamped.get("proposal_hash") != request.proposal_hash:
        return ExecutorReconciliation("not_applied")
    target.workspace = current
    return ExecutorReconciliation(
        "already_applied",
        result=_result(
            request,
            current,
            revision_before=max(request.expected_revision, current.revision - 1),
            item=existing,
        ),
        reason="This run's output is already filed.",
    )


SKILL_OUTPUT_EXECUTOR = ExecutorDefinition(
    executor_id=SKILL_OUTPUT_EXECUTOR_ID,
    concurrency=ExecutorConcurrency("parent_hashes"),
    implementation=execute_skill_output,
    reconciler=reconcile_skill_output,
)

EXECUTORS.register(SKILL_OUTPUT_EXECUTOR)


__all__ = [
    "SKILL_OUTPUT_EXECUTOR",
    "SKILL_OUTPUT_EXECUTOR_ID",
    "SkillOutputExecutorTarget",
    "execute_skill_output",
    "reconcile_skill_output",
    "skill_file_id",
]
