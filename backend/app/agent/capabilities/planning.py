"""Planning capability group of the audit workflow.

Owns the planning outcomes of the authoritative audit graph:
``planning.context_ready``, ``planning.apm_ready``, ``planning.cycle_ready``
and ``planning.rcm_ready``, and the two revisions an auditor may ask of them,
``planning.rcm_revised`` and ``planning.apm_revised``.
Drafting the tests an RCM row needs belongs to the tests capability group.

Each capability is declared here: its readiness, its semantic unit expansion,
and the registry keys for its declared context. The dependency edges come from
the authoritative graph in :mod:`agent.workflows.audit`; this module never
restates them.

Readiness in this group is existence, structural usability, *and* currency —
alone among the capability groups, because alone among them these artifacts
carry a ``workflow_parents`` stamp written by their executors inside the guarded
commit. Two things never make them stale. A *source*: a table or a document
arriving is the auditor's act, nothing in the graph produces it, and no planning
artifact declares it as a parent. And the *memorandum*: it is a live document
the auditor keeps editing through the engagement, and an edit to it is not a
statement that the cycle, the matrix and everything tested against them are
wrong. The stamp still records which memorandum they were drafted from — the
provenance, and the guard an in-flight commit is checked against — but currency
is read over the other parents only. A run that itself redrafts the memorandum
still reschedules what reads it through ``invalidate_on``; at rest, bringing the
plan into line with an edited memorandum is a request (``planning.rcm_revised``,
``planning.change_assessed``), never an inference.
"""

from __future__ import annotations

from ... import (
    artifact_kinds,
    artifact_provenance,
    cycle_rulesets,
    planning_delta,
    planning_revision,
    rcm_files,
)
from ...text import counted, verb
from ...workspaces import Workspace
from ..workflow import Capability, Readiness, UnitSpec
from ..workflows import audit as audit_workflow
from ._shared import Currency
from ._shared import currency as _currency
from ._shared import rows as _rows
from ._shared import single_unit as _single
from ._shared import with_currency as _with_currency

#: Parents an artifact records but is never held stale against at rest. The
#: memorandum is a live document: editing it must not invalidate the audit
#: drafted from it.
LIVE_PARENTS: frozenset[str] = artifact_kinds.LIVE_REFS


def _held_parents(stamp: dict | None) -> dict:
    """The part of a parent stamp that currency is assessed against."""

    return {
        ref: value
        for ref, value in dict(stamp or {}).items()
        if str(ref) not in LIVE_PARENTS
    }


CAPABILITY_IDS: tuple[str, ...] = (
    "planning.context_ready",
    "planning.apm_ready",
    "planning.cycle_ready",
    "planning.rcm_ready",
    "planning.change_assessed",
    "planning.rcm_revised",
    "planning.apm_revised",
)


# --------------------------------------------------------------------------- #
# planning.context_ready (P7A)
# --------------------------------------------------------------------------- #
def _context_ready(workspace: Workspace, _scope: dict) -> Readiness:
    context = workspace.planning.get("context") or {}
    if any(
        str(value or "").strip()
        for field, value in context.items()
        if field != "interview_answers"
    ) or context.get("interview_answers"):
        return Readiness("satisfied")
    # Whether anything has been imported is `sources.imported`'s question now,
    # and this capability depends on it, so an empty workspace reaches here
    # already blocked by the cascade rather than by a second copy of the test.
    return Readiness("missing", ("planning context has not been established",))


def _context_units(_workspace: Workspace, _scope: dict) -> list[UnitSpec]:
    return [
        UnitSpec(
            "planning_context",
            "planning_context",
            "Assemble planning context",
            (),
            (),
        )
    ]


def _planning_context_ready() -> Capability:
    return Capability(
        "planning.context_ready",
        "planning_context",
        "Planning context",
        "planning_context",
        audit_workflow.dependencies("planning.context_ready"),
        _context_ready,
        _context_units,
        context="planning.context",
        invalidate_on=("sources",),
    
        produces=("planning",),
        accepts_refs=(),
    )


# --------------------------------------------------------------------------- #
# planning.apm_ready (P7B)
# --------------------------------------------------------------------------- #
def _apm_ready(workspace: Workspace, _scope: dict) -> Readiness:
    markdown = str(workspace.planning.get("apm_markdown") or "").strip()
    if not markdown:
        return Readiness("missing", ("APM content is empty",))
    if not any(line.lstrip().startswith("#") for line in markdown.splitlines()):
        return Readiness("review_required", ("APM has no structured headings",))
    # Existence, structural usability — and currency against the one parent
    # the memorandum declares. Not against its *sources*: a table or a document
    # arriving does not make a memorandum wrong, and the whole point of the
    # invalidation model is that only a declared parent moving does.
    state = _currency(workspace, artifact_provenance.parents_of(workspace.planning))
    if state.stale:
        return Readiness(
            "stale",
            ("the memorandum was drafted against an earlier planning context",),
            details={"artifact_count": 1, **state.details},
        )
    return _with_currency(Readiness("satisfied", details={"artifact_count": 1}), state)


def _planning_apm_ready() -> Capability:
    return Capability(
        "planning.apm_ready",
        "apm",
        "Audit planning memorandum",
        "apm",
        audit_workflow.dependencies("planning.apm_ready"),
        _apm_ready,
        _single("apm", "Draft audit planning memorandum", "planning:context"),
        context="planning.apm",
        invalidate_on=("planning:context",),
    
        produces=("planning",),
        accepts_refs=(),
    )


# --------------------------------------------------------------------------- #
# planning.cycle_ready
# --------------------------------------------------------------------------- #
def _matrix_title(workspace: Workspace, instance: str) -> str:
    return rcm_files.title_of(workspace, instance)


def _named(workspace: Workspace, instance: str, readiness: Readiness) -> Readiness:
    """A matrix other than the default's readiness, its reasons naming it."""

    if instance == rcm_files.DEFAULT or readiness.satisfied:
        return readiness
    title = _matrix_title(workspace, instance)
    return Readiness(
        readiness.state,
        tuple(f"{title}: {reason}" for reason in readiness.reasons),
        readiness.blocking_on,
        {**readiness.details, "matrix": instance},
    )


#: Which unsatisfied matrix speaks for the capability: the most urgent state,
#: then the matrix order (the default first).
_URGENCY = ("missing", "stale", "blocked", "review_required")


def _combined(workspace: Workspace, results: list[tuple[str, Readiness]]) -> Readiness:
    """One capability readiness over the matrices it drafts (framework 4f).

    Satisfied only when every matrix is; then it is the default's, currency
    and all, which is what an engagement with one matrix always read.
    """

    pending = [(instance, result) for instance, result in results if not result.satisfied]
    if not pending:
        return results[0][1]
    instance, result = min(
        pending,
        key=lambda item: (
            _URGENCY.index(item[1].state) if item[1].state in _URGENCY else len(_URGENCY),
            [entry for entry, _ in results].index(item[0]),
        ),
    )
    chosen = _named(workspace, instance, result)
    if len(results) == 1:
        return chosen
    return Readiness(
        chosen.state,
        chosen.reasons,
        chosen.blocking_on,
        {**chosen.details, "matrices": [entry for entry, _ in pending]},
    )


def _cycle_ready(workspace: Workspace, _scope: dict) -> Readiness:
    """Every drafted matrix's cycle (framework 4f); see :func:`matrix_cycle_readiness`."""

    return _combined(
        workspace,
        [
            (instance, matrix_cycle_readiness(workspace, instance))
            for instance in rcm_files.drafted_instances(workspace)
        ],
    )


def _cycle_units(workspace: Workspace, _scope: dict) -> list[UnitSpec]:
    """One unit per drafted matrix whose cycle is not ready; the default's
    alone where every one is (a forced or invalidated redesign), as it always
    was."""

    pending = [
        instance
        for instance in rcm_files.drafted_instances(workspace)
        if not matrix_cycle_readiness(workspace, instance).satisfied
    ]
    return [_cycle_unit(workspace, instance) for instance in pending or [rcm_files.DEFAULT]]


def _cycle_unit(workspace: Workspace, instance: str) -> UnitSpec:
    if instance == rcm_files.DEFAULT:
        return UnitSpec("cycle", "cycle", "Design the cycle", ("planning:apm",), ("planning:apm",))
    return UnitSpec(
        rcm_files.unit_id("cycle", instance),
        "cycle",
        f"Design the cycle: {_matrix_title(workspace, instance)}",
        ("planning:apm",),
        {"parents": ["planning:apm"], "matrix": instance},
    )


def matrix_cycle_readiness(workspace: Workspace, instance: str = rcm_files.DEFAULT) -> Readiness:
    """Whether a matrix's cycle is designed, rules included, against today's schemas.

    The shape is read out of the memorandum's process flow, and it used to go
    stale whenever the memorandum moved. It no longer does: the memorandum is a
    live document, and an auditor editing it had every artifact from the cycle
    to the report declared out of date. Its only stamped parent is the
    memorandum, so a cycle that exists is current against it; re-reading it is
    the auditor's request.

    The rules are the other half, and they are written in the induced field
    vocabulary. The cycle stamps the schemas it was designed against
    (``schema_basis``); a schema induced or re-derived since makes the cycle
    stale, so the rules are proposed again against the fields that exist now.
    A cycle drafted before the design proposed its own rules carries no stamp:
    where schemas exist and no ruleset was ever proposed, it is missing its
    rules; where one was, it is left as it stands.
    """
    instance = str(instance or "").strip() or rcm_files.DEFAULT
    cycle = rcm_files.cycle(workspace, instance)
    steps = cycle.get("steps") or []
    if not steps:
        return Readiness("missing", ("no cycle has been designed",))
    current_basis = cycle_rulesets.schema_basis(workspace, instance)
    stamped_basis = cycle.get("schema_basis")
    if (
        stamped_basis is None
        and instance != rcm_files.DEFAULT
        and cycle.get("created_by") == "user"
    ):
        # Another matrix's steps, written by hand or taken from its workbook:
        # the auditor's shape, owing no rules until someone asks for them.
        return _with_currency(
            Readiness("satisfied", details={"artifact_count": len(steps)}),
            Currency("unstamped"),
        )
    if instance != rcm_files.DEFAULT and cycle.get("scope_sha1") != rcm_files.scope_sha1(
        workspace, instance
    ):
        # Drafted from the tables, documents and memos the matrix covered then
        # (slice 3): covering others is a different matrix to draft.
        return Readiness(
            "stale",
            ("the matrix's scope changed after its cycle was drafted",),
            details={"artifact_count": len(steps)},
        )
    if stamped_basis is None:
        if current_basis and not cycle_rulesets.list_rulesets(workspace, instance):
            return Readiness(
                "missing",
                ("the cycle has steps and no rules linking its documents",),
                details={"artifact_count": len(steps)},
            )
    elif str(stamped_basis) != current_basis:
        return Readiness(
            "stale",
            (
                "document schemas were induced or changed after the cycle's "
                "rules were proposed",
            ),
            details={"artifact_count": len(steps)},
        )
    state = _currency(workspace, _held_parents(artifact_provenance.parents_of(cycle)))
    if state.stale:
        return Readiness(
            "stale",
            ("the cycle was designed against earlier planning",),
            details={"artifact_count": len(steps), **state.details},
        )
    return _with_currency(
        Readiness("satisfied", details={"artifact_count": len(steps)}), state
    )


def _planning_cycle_ready() -> Capability:
    return Capability(
        "planning.cycle_ready",
        "cycle",
        "Cycle design",
        "cycle",
        audit_workflow.dependencies("planning.cycle_ready"),
        _cycle_ready,
        _cycle_units,
        context="planning.cycle",
        invalidate_on=("planning:apm",),
    
        produces=("planning",),
        accepts_refs=(),
    )


# --------------------------------------------------------------------------- #
# planning.rcm_ready (P7C)
# --------------------------------------------------------------------------- #
def _drafted(workspace: Workspace, scope: dict, matrix: str | None = None) -> list[dict]:
    """The rows in scope that drafting owns: those of a drafted matrix (4f),
    or of the one named. A row in a matrix that is not drafted was imported or
    written there, and is never redrafted or revised from the memorandum."""

    drafted = set(rcm_files.drafted_instances(workspace))
    return [
        row
        for row in _rows(workspace, scope)
        if rcm_files.instance_of(row) in drafted
        and (matrix is None or rcm_files.instance_of(row) == matrix)
    ]


def revision_matrices(workspace: Workspace, scope: dict) -> list[str]:
    """The drafted matrices a revision request's rows are in, in matrix order.

    A revision decides over one matrix's rows at a time: a merge folds a row
    into a survivor beside it, and an addition lands in the matrix revised.
    """

    held = {rcm_files.instance_of(row) for row in _drafted(workspace, scope)}
    instruction, assessment, _key = revision_request(scope, "rcm")
    if assessment and not instruction and workspace.rcm_files:
        # Applying a change assessment revises the matrices it asks changes
        # of, and leaves the others as they stand.
        held &= set(planning_revision.assessment_matrices(workspace, assessment))
    return [matrix for matrix in rcm_files.drafted_instances(workspace) if matrix in held]


def revision_key(key: str, matrix: str) -> str:
    """The key one matrix's part of a request is filed under; the default's
    is the request's own, as it always was."""

    return key if matrix == rcm_files.DEFAULT else f"{key}.{matrix}"


def _considered(workspace: Workspace, scope: dict) -> list[str]:
    """The drafted matrices a request over these rows concerns.

    Every drafted matrix where the request does not narrow the rows; where it
    names rows, the matrices holding them. None where every row it names is in
    a matrix kept by hand: there is nothing to draft, and falling back to the
    default there redrafted the default matrix — a new row and rewritten ones —
    for a request to test two rows just moved out of it (6d re-run, P10). The
    default alone where the request names no row and none exists, which reads
    as it always did: no rows, a matrix to draft.
    """

    in_scope = _rows(workspace, scope)
    held = {rcm_files.instance_of(row) for row in in_scope}
    wide = len(in_scope) == len(workspace.rcm)
    chosen = [
        instance
        for instance in rcm_files.drafted_instances(workspace)
        if wide or instance in held
    ]
    if chosen:
        return chosen
    if in_scope and not wide:
        return []
    return [rcm_files.DEFAULT]


def _rcm_ready(workspace: Workspace, scope: dict) -> Readiness:
    """Every drafted matrix in scope (framework 4f); see :func:`matrix_rcm_readiness`."""

    considered = _considered(workspace, scope)
    if not considered:
        # The rows named exist, in matrices nobody drafts: nothing to do here.
        return Readiness("satisfied", details={"artifact_count": len(_rows(workspace, scope))})
    return _combined(
        workspace,
        [
            (instance, matrix_rcm_readiness(workspace, scope, instance))
            for instance in considered
        ],
    )


def _rcm_units(workspace: Workspace, scope: dict) -> list[UnitSpec]:
    """One unit per drafted matrix in scope whose rows are not ready; the
    default's alone where every one is, as it always was."""

    considered = _considered(workspace, scope)
    if not considered:
        return []
    pending = [
        instance
        for instance in considered
        if not matrix_rcm_readiness(workspace, scope, instance).satisfied
    ]
    return [_rcm_unit(workspace, instance) for instance in pending or [rcm_files.DEFAULT]]


def _rcm_unit(workspace: Workspace, instance: str) -> UnitSpec:
    if instance == rcm_files.DEFAULT:
        parents = ("planning:apm", "planning:cycle")
        return UnitSpec("rcm", "rcm", "Draft risk and control matrix", parents, parents)
    parents = ("planning:apm", rcm_files.cycle_ref(instance))
    return UnitSpec(
        rcm_files.unit_id("rcm", instance),
        "rcm",
        f"Draft {_matrix_title(workspace, instance)}",
        parents,
        {"parents": list(parents), "matrix": instance},
    )


def matrix_rcm_readiness(
    workspace: Workspace, scope: dict, instance: str = rcm_files.DEFAULT
) -> Readiness:
    """Whether one matrix's rows in scope are drafted, usable and current."""

    instance = str(instance or "").strip() or rcm_files.DEFAULT
    rows = [row for row in _rows(workspace, scope) if rcm_files.instance_of(row) == instance]
    if not rows:
        return Readiness(
            "missing",
            ("no RCM rows exist for the requested scope",),
            details={"artifact_count": 0},
        )
    invalid = [
        row["id"]
        for row in rows
        if not str(row.get("risk") or "").strip()
        or not str(row.get("control") or "").strip()
    ]
    if invalid:
        return Readiness(
            "review_required",
            (f"{counted(len(invalid), 'RCM row')} {verb(len(invalid), 'lacks', 'lack')} a risk or control",),
            details={"artifact_count": len(rows)},
        )
    # Currency is per row, because the matrix is committed per row and the
    # executor reconciles per row. Readiness is whole-matrix — one stale row
    # schedules the stage — and the stage then redrafts the matrix, preserving
    # every auditor-owned row exactly as it does today.
    # The memorandum is not among the parents read: editing it is not a reason
    # to call the matrix wrong. The cycle is — a reshaped cycle leaves rows
    # naming steps it no longer has.
    states = [
        _currency(workspace, _held_parents(artifact_provenance.parents_of(row)))
        for row in rows
    ]
    outdated = [row["id"] for row, state in zip(rows, states) if state.stale]
    if outdated:
        return Readiness(
            "stale",
            (
                f"{counted(len(outdated), 'RCM row')} "
                f"{verb(len(outdated), 'was', 'were')} drafted against earlier "
                "planning",
            ),
            details={
                "artifact_count": len(rows),
                "currency": "stale",
                "moved": list(
                    dict.fromkeys(ref for state in states for ref in state.moved)
                ),
                "stale_rows": outdated,
            },
        )
    return _with_currency(
        Readiness("satisfied", details={"artifact_count": len(rows)}),
        Currency("current")
        if any(state.state == "current" for state in states)
        else Currency("unstamped"),
    )


def _planning_rcm_ready() -> Capability:
    return Capability(
        "planning.rcm_ready",
        "rcm",
        "Risk and control matrix",
        "rcm",
        audit_workflow.dependencies("planning.rcm_ready"),
        _rcm_ready,
        _rcm_units,
        context="planning.rcm",
        invalidate_on=("planning:apm", "planning:cycle"),
    
        produces=("rcm",),
        accepts_refs=(),
    )


# --------------------------------------------------------------------------- #
# planning.change_assessed (step 9)
# --------------------------------------------------------------------------- #
def _assessed_documents(scope: dict) -> tuple[str, ...]:
    """The documents this request asked about, in request order."""

    refs = [str(value) for value in scope.get("target_refs") or []]
    named = [ref.split(":", 1)[1] for ref in refs if ref.startswith("document:")]
    return tuple(dict.fromkeys(value for value in named if value))


def _change_assessed(workspace: Workspace, scope: dict) -> Readiness:
    """Whether this exact question has already been answered.

    Not "is the memorandum current" — the framework does not ask that, and this
    capability is not a watch. The question is narrower and answerable: has an
    assessment been made against *these* documents, *this* memorandum and *this*
    matrix. Change any of the three and the stored answer is an answer to a
    different question, so readiness goes missing and the outcome re-runs.
    """

    documents = _assessed_documents(scope)
    if not documents:
        return Readiness(
            "blocked",
            ("name the documents to assess",),
            details={"assessed": 0},
        )
    # What the assessment compares against is now a pair of dependency edges
    # rather than a second existence check written out here. The edges could
    # not be declared while a scheduled dependency was itself a reason to
    # rewrite settled work — naming the memorandum would have rewritten it —
    # and now that only a declared parent moving does that, the graph says it
    # once and the projection reports it blocked for free.
    basis = planning_delta.basis_sha1(workspace, list(documents))
    assessment = planning_delta.load(workspace, basis)
    if assessment is None:
        return Readiness(
            "missing",
            (f"{counted(len(documents), 'document')} not yet assessed",),
            details={"documents": list(documents)},
        )
    return Readiness(
        "satisfied",
        details={"impact": assessment.get("impact"), "basis_sha1": basis},
    )


def _change_assessment_units(workspace: Workspace, scope: dict) -> list[UnitSpec]:
    documents = _assessed_documents(scope)
    if not documents:
        return []
    basis = planning_delta.basis_sha1(workspace, list(documents))
    if planning_delta.load(workspace, basis) is not None and not _forced(scope):
        return []
    return [
        UnitSpec(
            "change_assessment",
            "change_assessment",
            f"Assess what {counted(len(documents), 'document')} changes",
            tuple(f"document:{value}" for value in documents),
            {"document_ids": list(documents), "basis_sha1": basis},
        )
    ]


def _forced(scope: dict) -> bool:
    return str(scope.get("generation_mode") or "") == "force"


def _planning_change_assessed() -> Capability:
    return Capability(
        "planning.change_assessed",
        "change_assessment",
        "Change assessment",
        "delta_review",
        audit_workflow.dependencies("planning.change_assessed"),
        _change_assessed,
        _change_assessment_units,
        context="planning.delta",
        # The assessment reads the memorandum and the matrix, and is invalid
        # the moment either moves — which the basis already encodes, but a
        # reader of the declaration should not have to derive that.
        invalidate_on=("planning:apm", "rcm"),
        produces=(),
        accepts_refs=("document",),
    )


# --------------------------------------------------------------------------- #
# planning.rcm_revised / planning.apm_revised — revisions an auditor asked for
# --------------------------------------------------------------------------- #
def revision_request(scope: dict, kind: str) -> tuple[str, str, str]:
    """What this revision was asked, and the key its answer is filed under.

    One derivation for the readiness, the expansion and the binder, so the three
    cannot disagree about which request a record answers.
    """

    instruction = str(scope.get("instruction") or "").strip()
    assessment = str(scope.get("from_assessment") or "").strip()
    key = planning_revision.request_key(
        kind,
        instruction=instruction,
        assessment=assessment,
        target_refs=scope.get("target_refs") or [],
    )
    return instruction, assessment, key


def _assessment_names_changes(workspace: Workspace, basis: str, kind: str) -> bool:
    """Whether a change assessment on file asks anything of this artifact."""

    if not basis:
        return False
    assessment = planning_delta.load(workspace, basis) or {}
    return bool(assessment.get(f"{kind}_changes"))


def _rcm_revised(workspace: Workspace, scope: dict) -> Readiness:
    """Whether the matrix already reads the way this request asked.

    Not "is the matrix good": a revision is a requested outcome, and the only
    question its readiness can answer is whether *this* request has been carried
    out against the rows as they stand. A matrix out of date with its cycle is
    refused rather than redrafted first — a revision that quietly triggers a
    regeneration has done something nobody asked for.

    Answered per matrix (framework 4f): a request whose rows are in two drafted
    matrices is two revisions, each filed and checked on its own, and the most
    urgent answer leads.
    """

    instruction, assessment, _key = revision_request(scope, "rcm")
    if not instruction and not _assessment_names_changes(workspace, assessment, "rcm"):
        return Readiness("blocked", ("say what should change in the matrix",))
    if not _drafted(workspace, {}):
        return Readiness("blocked", ("there is no matrix to revise; draft it first",))
    matrices = revision_matrices(workspace, scope)
    if not matrices:
        return Readiness("blocked", ("none of the named rows is in a drafted matrix",))
    results = [
        (matrix, matrix_rcm_revision_readiness(workspace, scope, matrix)) for matrix in matrices
    ]
    pending = [(matrix, result) for matrix, result in results if result.state != "satisfied"]
    if not pending:
        return Readiness(
            "satisfied",
            details={
                "artifact_count": sum(
                    int(result.details.get("artifact_count") or 0) for _m, result in results
                )
            },
        )
    matrix, result = next(
        (
            (matrix, result)
            for state in ("blocked", "missing")
            for matrix, result in pending
            if result.state == state
        ),
        pending[0],
    )
    named = _named(workspace, matrix, result)
    details = dict(named.details)
    if len(matrices) > 1:
        details["matrices"] = [item for item, _result in pending]
    return Readiness(named.state, named.reasons, details=details)


def matrix_rcm_revision_readiness(workspace: Workspace, scope: dict, matrix: str) -> Readiness:
    """Whether one matrix's rows read the way this request asked."""

    _instruction, _assessment, key = revision_request(scope, "rcm")
    rows = _drafted(workspace, scope, matrix)
    record = planning_revision.load(workspace, "rcm", revision_key(key, matrix))
    if record is not None and record.get("applied_sha1") == planning_revision.rcm_scope_sha1(rows):
        return Readiness(
            "satisfied",
            details={"artifact_count": len(rows), "revised_by_run": record.get("run_id")},
        )
    if not rows:
        return Readiness("blocked", ("none of the named rows is in the matrix",))
    if matrix_rcm_readiness(workspace, scope, matrix).state == "stale":
        return Readiness(
            "blocked",
            (
                "the matrix is out of date with its cycle; redraft it "
                "(planning.rcm_ready) before revising it",
            ),
        )
    return Readiness(
        "missing",
        (f"{counted(len(rows), 'RCM row')} not yet revised as asked",),
        details={"artifact_count": len(rows)},
    )


def _rcm_revision_units(workspace: Workspace, scope: dict) -> list[UnitSpec]:
    """One unit per drafted matrix whose rows the request names and has not
    yet revised; the default's id is ``rcm_revision``, as it always was."""

    instruction, assessment, key = revision_request(scope, "rcm")
    if not instruction and not _assessment_names_changes(workspace, assessment, "rcm"):
        return []
    # Each matrix on its own: one held back by a stale cycle does not hold
    # back another's revision.
    units = []
    for matrix in revision_matrices(workspace, scope):
        if matrix_rcm_revision_readiness(workspace, scope, matrix).state != "missing":
            continue
        rows = _drafted(workspace, scope, matrix)
        title = (
            f"Revise {counted(len(rows), 'RCM row')} as asked"
            if matrix == rcm_files.DEFAULT
            else f"Revise {counted(len(rows), 'RCM row')} of {_matrix_title(workspace, matrix)} as asked"
        )
        units.append(
            UnitSpec(
                rcm_files.unit_id("rcm_revision", matrix),
                "rcm_revision",
                title,
                tuple(f"rcm:{row['id']}" for row in rows),
                {
                    "request_key": revision_key(key, matrix),
                    "row_ids": [str(row["id"]) for row in rows],
                    **({"matrix": matrix} if matrix != rcm_files.DEFAULT else {}),
                },
            )
        )
    return units


def _planning_rcm_revised() -> Capability:
    return Capability(
        "planning.rcm_revised",
        "rcm_revision",
        "Matrix revision",
        "rcm_revision",
        audit_workflow.dependencies("planning.rcm_revised"),
        _rcm_revised,
        _rcm_revision_units,
        context="planning.rcm_revision",
        invalidate_on=("planning:apm", "rcm"),
        produces=("rcm",),
        accepts_refs=("rcm",),
        redoes_named=("rcm",),
    )


def _apm_revised(workspace: Workspace, scope: dict) -> Readiness:
    """Whether the memorandum already reads the way this request asked.

    Staleness is not refused here, unlike the matrix: a memorandum behind its
    planning context is still the document the auditor wants a section of
    rewritten, and a revision leaves its parent stamp alone, so it stays as
    stale as it was rather than being declared current by an edit.
    """

    instruction, assessment, key = revision_request(scope, "apm")
    if not instruction and not _assessment_names_changes(workspace, assessment, "apm"):
        return Readiness("blocked", ("say what should change in the memorandum",))
    record = planning_revision.load(workspace, "apm", key)
    if record is not None and record.get("applied_sha1") == planning_revision.apm_scope_sha1(workspace):
        return Readiness(
            "satisfied",
            details={"artifact_count": 1, "revised_by_run": record.get("run_id")},
        )
    if not str(workspace.planning.get("apm_markdown") or "").strip():
        return Readiness("blocked", ("there is no memorandum to revise; draft it first",))
    return Readiness("missing", ("the memorandum is not yet revised as asked",))


def _apm_revision_units(workspace: Workspace, scope: dict) -> list[UnitSpec]:
    _instruction, _assessment, key = revision_request(scope, "apm")
    if _apm_revised(workspace, scope).state != "missing":
        return []
    return [
        UnitSpec(
            "apm_revision",
            "apm_revision",
            "Revise the memorandum as asked",
            ("planning:apm",),
            {"request_key": key},
        )
    ]


def _planning_apm_revised() -> Capability:
    return Capability(
        "planning.apm_revised",
        "apm_revision",
        "Memorandum revision",
        "apm_revision",
        audit_workflow.dependencies("planning.apm_revised"),
        _apm_revised,
        _apm_revision_units,
        context="planning.apm_revision",
        invalidate_on=("planning:apm",),
        produces=("planning",),
        accepts_refs=(),
    )


# Locally-owned declaration builders keyed by capability ID.
_BUILDERS = {
    "planning.context_ready": _planning_context_ready,
    "planning.apm_ready": _planning_apm_ready,
    "planning.cycle_ready": _planning_cycle_ready,
    "planning.rcm_ready": _planning_rcm_ready,
    "planning.change_assessed": _planning_change_assessed,
    "planning.rcm_revised": _planning_rcm_revised,
    "planning.apm_revised": _planning_apm_revised,
}


def capabilities() -> tuple[Capability, ...]:
    """Return this group's capability declarations in authoritative order."""

    return tuple(_BUILDERS[capability_id]() for capability_id in CAPABILITY_IDS)
