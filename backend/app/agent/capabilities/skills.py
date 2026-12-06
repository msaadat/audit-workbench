"""The ``skills.ran`` capability: one skill, over the inputs a request names.

A request names exactly one skill (``skill:<name>``) and the inputs it runs on
(``document:<id>``, ``table:<name>``, or any other artifact ref). The inputs are
checked against what the skill declares — each must be of a kind the skill
reads, no kind past its ``max``, every required kind present — so a skill is
never run on something its author did not mean it for.

A run is keyed by the skill's version, the current hash of every input and the
auditor's instruction. The same question asked again is answered from disk:
readiness is satisfied by the file that key already produced. Any of the three
moving is a new question.

An ``over_notes`` skill (slice S4) runs once per document it names, over that
document's section notes: one unit and one file per document, so one document
never spends the budget another needed. Its key adds each document's notes
(``section_notes_index_sha``), since a re-analysed document is a new question
even where its file is unchanged, and a document with no notes yet is a
blocked request naming the analysis it needs rather than a run over nothing.
"""

from __future__ import annotations

from dataclasses import dataclass

from ... import skills as skill_store
from ...artifact_hashes import parent_hashes
from ...workspaces import Workspace, WorkspaceError
from ..workflow import Capability, Readiness, UnitSpec, canonical_sha1
from ..workflows import skills as skills_workflow

CAPABILITY_IDS: tuple[str, ...] = ("skills.ran",)

SKILL_CONTEXT = {"skill_single": "skills.single", "skill_notes": "skills.over_notes"}


@dataclass(frozen=True)
class SkillUnit:
    """One unit of a skill run: the run whole, or one document of it."""

    unit_id: str
    kind: str
    title: str
    parent_refs: tuple[str, ...]
    run_key: str
    document_id: str | None = None


@dataclass(frozen=True)
class SkillRunRequest:
    """One resolved skill run: what it runs, on what, and its key."""

    skill: dict
    input_refs: tuple[str, ...]
    instruction: str
    run_key: str
    #: Per document of an ``over_notes`` run, the key of that document's own
    #: question: the skill, that document and its notes, the instruction. A
    #: re-analysed document is a new question; the others are not.
    document_keys: tuple[tuple[str, str], ...] = ()

    @property
    def unit_id(self) -> str:
        return f"skill:{self.skill['name']}:{self.run_key[:12]}"

    @property
    def unit_kind(self) -> str:
        return "skill_script" if self.skill["mode"] == "script" else "skill_single"

    @property
    def parent_refs(self) -> tuple[str, ...]:
        return (f"skill:{self.skill['name']}", *self.input_refs)

    @property
    def units(self) -> tuple[SkillUnit, ...]:
        """The units this run expands to: one, or one per document."""

        name = self.skill["name"]
        if self.skill["mode"] != "over_notes":
            return (
                SkillUnit(
                    self.unit_id, self.unit_kind, f"Run skill {name}",
                    self.parent_refs, self.run_key,
                ),
            )
        units = []
        keys = dict(self.document_keys)
        for ref in self.input_refs:
            document_id = ref.split(":", 1)[1]
            key = keys[document_id]
            units.append(
                SkillUnit(
                    f"skill:{name}:{key[:12]}", "skill_notes",
                    f"Run skill {name} over {document_id}",
                    (f"skill:{name}", ref), key, document_id,
                )
            )
        return tuple(units)

    def unit(self, unit_id: str) -> SkillUnit | None:
        return next((unit for unit in self.units if unit.unit_id == unit_id), None)


def _input_kind(ref: str) -> str:
    kind = str(ref).split(":", 1)[0]
    if kind in ("document", "table"):
        return kind
    if kind == "join":
        return "table"
    return "artifact"


def _canonical_input_ref(workspace: Workspace, ref: str) -> str:
    """Normalize ``table:<join>`` (as listed by the index) to ``join:<join>``."""

    kind, sep, item_id = str(ref).partition(":")
    if sep and kind == "table":
        table_names = {str(item.get("name") or "") for item in workspace.tables}
        join_names = {str(item.get("name") or "") for item in workspace.joins}
        if item_id not in table_names and item_id in join_names:
            return f"join:{item_id}"
    return str(ref)


def resolve_run(workspace: Workspace, scope: dict) -> SkillRunRequest:
    """The run a scope asks for, or a ``WorkspaceError`` saying what is wrong."""

    refs = [str(ref) for ref in scope.get("target_refs") or [] if str(ref) != "workspace:current"]
    named = [ref.split(":", 1)[1] for ref in refs if ref.startswith("skill:")]
    if len(named) != 1:
        raise WorkspaceError("Name exactly one skill to run, as skill:<name>.")
    definition = skill_store.load_skill(workspace, named[0])
    inputs = [
        _canonical_input_ref(workspace, ref)
        for ref in refs
        if not ref.startswith("skill:")
    ]
    declared: dict[str, list[dict]] = {}
    for item in definition["inputs"]:
        declared.setdefault(item["kind"], []).append(item)
    counts: dict[str, int] = {}
    for ref in inputs:
        kind = _input_kind(ref)
        if kind not in declared:
            raise WorkspaceError(
                f"Skill '{definition['name']}' does not read {kind}s, so '{ref}' cannot be its input."
            )
        counts[kind] = counts.get(kind, 0) + 1
    for kind, items in declared.items():
        max_allowed = sum(int(item["max"]) for item in items)
        if counts.get(kind, 0) > max_allowed:
            raise WorkspaceError(
                f"Skill '{definition['name']}' reads at most {max_allowed} {kind}(s)."
            )
        required = [item for item in items if item["required"]]
        if counts.get(kind, 0) < len(required):
            missing = required[counts.get(kind, 0)]
            raise WorkspaceError(
                f"Skill '{definition['name']}' needs its '{missing['name']}' input: name a {kind}."
            )
    instruction = str(scope.get("instruction") or "").strip()
    # Hashing an input that is not there names the problem precisely; the
    # projection returns None for an absent artifact rather than raising.
    hashes = parent_hashes(workspace, inputs)
    absent = [ref for ref in inputs if hashes.get(ref) == canonical_sha1(None)]
    if absent:
        raise WorkspaceError(f"The skill's input '{absent[0]}' does not exist.")
    material = {
        "skill": definition["version"],
        "inputs": dict(sorted(hashes.items())),
        "instruction": instruction,
    }
    document_keys: tuple[tuple[str, str], ...] = ()
    if definition["mode"] == "over_notes":
        notes = _notes_digests(workspace, definition["name"], inputs)
        material["notes"] = notes
        document_keys = tuple(
            (
                document_id,
                canonical_sha1(
                    {
                        "skill": definition["version"],
                        "input": hashes[f"document:{document_id}"],
                        "notes": digest,
                        "instruction": instruction,
                    }
                ),
            )
            for document_id, digest in notes.items()
        )
    run_key = canonical_sha1(material)
    return SkillRunRequest(
        skill={
            key: definition[key]
            for key in (
                "name", "scope", "version", "mode", "output_kind", "description", "note_fields",
            )
        },
        input_refs=tuple(inputs),
        instruction=instruction,
        run_key=run_key,
        document_keys=document_keys,
    )


def _notes_digests(workspace: Workspace, skill: str, inputs: list[str]) -> dict[str, str]:
    """Each named document's section notes, as the hash its analysis left."""

    from ... import document_analysis, documents

    digests: dict[str, str] = {}
    for ref in inputs:
        document_id = ref.split(":", 1)[1]
        digest = document_analysis.section_notes_index_sha(workspace, document_id)
        if not digest:
            document = next(
                (item for item in workspace.documents if str(item.get("id")) == document_id),
                None,
            )
            raise WorkspaceError(
                f"Skill '{skill}' reads section notes, and "
                f"'{documents.reference_name(document, document_id)}' has none yet: "
                "analyse the document first."
            )
        digests[document_id] = digest
    return digests


def _answered(workspace: Workspace, run_key: str) -> dict | None:
    return next(
        (item for item in workspace.files if item.get("run_key") == run_key),
        None,
    )


def _ran_ready(workspace: Workspace, scope: dict) -> Readiness:
    try:
        request = resolve_run(workspace, scope)
    except WorkspaceError as error:
        return Readiness("blocked", (str(error),))
    answered = [_answered(workspace, unit.run_key) for unit in request.units]
    if all(item is not None for item in answered):
        ids = [item["id"] for item in answered if item is not None]
        return Readiness(
            "satisfied",
            details={"file_id": ids[0], **({"file_ids": ids} if len(ids) > 1 else {})},
        )
    return Readiness(
        "missing",
        (f"skill '{request.skill['name']}' has not run on these inputs",),
        details={"skill": request.skill["name"], "inputs": len(request.input_refs)},
    )


def _ran_units(workspace: Workspace, scope: dict) -> list[UnitSpec]:
    try:
        request = resolve_run(workspace, scope)
    except WorkspaceError:
        return []
    forced = str(scope.get("generation_mode") or "") == "force"
    return [
        UnitSpec(
            unit.unit_id,
            unit.kind,
            unit.title,
            unit.parent_refs,
            {"run_key": unit.run_key, **({"document_id": unit.document_id} if unit.document_id else {})},
        )
        for unit in request.units
        if forced or _answered(workspace, unit.run_key) is None
    ]


def _skills_ran() -> Capability:
    return Capability(
        "skills.ran",
        "skill_run",
        "Skill run",
        "skill",
        skills_workflow.dependencies("skills.ran"),
        _ran_ready,
        _ran_units,
        context=SKILL_CONTEXT,
        produces=("file",),
        accepts_refs=("skill", "document", "table"),
    )


def capabilities() -> tuple[Capability, ...]:
    return (_skills_ran(),)


__all__ = [
    "CAPABILITY_IDS",
    "SKILL_CONTEXT",
    "SkillRunRequest",
    "SkillUnit",
    "capabilities",
    "resolve_run",
]
