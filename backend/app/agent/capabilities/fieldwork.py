"""Fieldwork capability group of the audit workflow.

Owns the fieldwork and roll-up outcomes of the authoritative audit graph:
``fieldwork.executed`` and ``results.rolled_up``. The tests themselves — their
plans and their executable specifications — belong to the tests capability group.

Each capability is declared here: its readiness (existence and structural
usability only), its semantic unit expansion, and the registry keys for its
declared context. The dependency edges come from the authoritative graph in
:mod:`agent.workflows.audit`; this module never restates them.
"""

from __future__ import annotations

from ... import rcm_execution
from ...text import counted, verb
from ...workspaces import Workspace
from ..workflow import (
    Capability,
    Readiness,
    UnitSpec,
    semantic_unit_id,
)
from ..workflows import audit as audit_workflow
from .doc_tests import DOCUMENT_TEST_CONTEXT, document_test_units
from ._shared import narrows_rows as _narrows_rows
from ._shared import requirements_only as _requirements_only
from ._shared import rows as _rows
from ._shared import single_unit as _single
from ._shared import target_rcm_ids as _target_rcm_ids

CAPABILITY_IDS: tuple[str, ...] = (
    "fieldwork.executed",
    "results.rolled_up",
)


def _scoped_manifest(
    workspace: Workspace,
    scope: dict,
    document_tests: rcm_execution.DocumentTestIndex | None = None,
) -> list[dict]:
    selected = set(_target_rcm_ids(workspace, scope))
    return [
        item
        for item in rcm_execution.test_manifest(workspace, document_tests)
        if item["rcm_id"] in selected and item["specified"]
    ]


# --------------------------------------------------------------------------- #
# fieldwork.executed (P7F)
# --------------------------------------------------------------------------- #
def execution_state(
    workspace: Workspace,
    scope: dict,
    document_tests: rcm_execution.DocumentTestIndex | None = None,
) -> dict[str, list[dict]]:
    """Every scoped test, by what fieldwork still owes it.

    The one classification behind this capability's readiness and the
    engagement record's fieldwork row, so the row cannot name a test as needing
    the auditor while readiness reports the stage settled — which it did, from
    the milestone of a run whose two blocked tests had since been redrafted and
    answered.
    """

    state: dict[str, list[dict]] = {
        "done": [], "pending": [], "review": [], "blocked": [],
    }
    for test in _scoped_manifest(workspace, scope, document_tests):
        # A test with a durable result — or an explicit auditor conclusion —
        # counts as settled for fieldwork. Whether a result predates changed
        # inputs (``result_stale``) is currency, not structural usability, and
        # is not assessed by the framework.
        if test.get("has_durable_result") or test.get("auditor_concluded"):
            state["done"].append(test)
        elif not test.get("executable"):
            state["review"].append(test)
        elif test.get("status") == "blocked":
            state["blocked"].append(test)
        elif test.get("status") == "review_required" and test["kind"] == "doctest":
            state["review"].append(test)
        else:
            state["pending"].append(test)
    return state


def _execution_ready(workspace: Workspace, scope: dict) -> Readiness:
    state = execution_state(workspace, scope)
    pending, review, blocked = state["pending"], state["review"], state["blocked"]
    details = {
        "pending": len(pending),
        "review_required": len(review),
        "blocked": len(blocked),
    }
    if pending:
        return Readiness(
            "missing",
            (f"{counted(len(pending), 'execution artifact')} {verb(len(pending), 'has', 'have')} not run",),
            details=details,
        )
    if review:
        return Readiness(
            "review_required",
            (f"{counted(len(review), 'execution artifact')} {verb(len(review), 'requires', 'require')} auditor review",),
            details=details,
        )
    if blocked:
        return Readiness(
            "review_required",
            (f"{counted(len(blocked), 'execution artifact')} {verb(len(blocked), 'is', 'are')} blocked on evidence",),
            details=details,
        )
    return Readiness("satisfied", details=details)


def _execution_units(workspace: Workspace, scope: dict) -> list[UnitSpec]:
    units = []
    for test in _scoped_manifest(workspace, scope):
        if (
            test.get("has_durable_result") or test.get("auditor_concluded")
        ) and scope.get("generation_mode") != "force":
            continue
        if test["kind"] == "datatest":
            units.append(
                UnitSpec(
                    semantic_unit_id("data_test_execution", test["test_id"]),
                    "data_test_execution",
                    f"Run data test — {test['title']}",
                    (f"rcm:{test['rcm_id']}", f"datatest:{test['test_id']}"),
                    test,
                )
            )
            continue
        # One expansion, two graphs. A Document Test fans out the same way
        # whether an audit run or a standalone request scheduled it; the only
        # audit-specific parts are the RCM row it covers and the manifest title
        # the auditor sees.
        units.extend(
            document_test_units(
                workspace,
                test["test_id"],
                forced=scope.get("generation_mode") == "force",
                title=test["title"],
                parent_refs=(f"rcm:{test['rcm_id']}",),
            )
        )
    return units


def _fieldwork_executed() -> Capability:
    return Capability(
        "fieldwork.executed",
        "execution",
        "Fieldwork execution",
        "mixed_execution",
        audit_workflow.dependencies("fieldwork.executed"),
        _execution_ready,
        _execution_units,
        context=DOCUMENT_TEST_CONTEXT,
        invalidate_on=("test", "evidence"),
    
        produces=("datatest", "doctest_item"),
        accepts_refs=("rcm",),
    )


# --------------------------------------------------------------------------- #
# results.rolled_up (P7G)
# --------------------------------------------------------------------------- #
def _rollup_ready(workspace: Workspace, scope: dict) -> Readiness:
    """Whether the matrix has been concluded on, not merely rolled up.

    Carrying an ``execution_rollup`` dict used to be the whole test, which every
    rolled row satisfies whatever it concluded. The engagement record asks the
    stricter question — has this row reached a conclusion — so on a matrix whose
    tests ran but were never concluded the two disagreed: readiness said
    satisfied, the run reused the capability and reported that nothing needed
    doing, and the record redrew the Run button it had just refused to act on.
    Both now read `rcm_execution.unconcluded_rows`, so the button and the
    scheduler cannot mean different things by "concluded".

    Derived fresh rather than read off the rows, and derived without disturbing
    them. Readiness is asked before the roll-up runs, and the stored conclusion
    is what the evidence said when it was last computed; a test concluded since
    would otherwise leave the capability reporting work that no longer exists.
    """
    # A requirement answered "No" is a result the roll-up raises an
    # observation from, as it does from a failed test. Only a roll-up over
    # every criterion does, so a request naming rows does not ask about them.
    if not _narrows_rows(workspace, scope) and not rcm_execution.answer_observations_current(
        workspace
    ):
        return Readiness(
            "missing",
            ("answers recording an exception are not yet observations",),
        )
    if _requirements_only(workspace, scope):
        return Readiness("satisfied", details={"answers_only": True})
    rcm_rows = _rows(workspace, scope)
    # A risk with no control is a result as an answer is, and the roll-up
    # raises its observation.
    if not rcm_execution.control_gap_observations_current(
        workspace, {str(row["id"]) for row in rcm_rows}
    ):
        return Readiness(
            "missing",
            ("risks with no control identified are not yet observations",),
        )
    missing = [row["id"] for row in rcm_rows if not row.get("execution_rollup")]
    if missing:
        return Readiness(
            "missing", (f"{counted(len(missing), 'RCM row')} {verb(len(missing), 'has', 'have')} not been rolled up",)
        )
    scoped = {row["id"] for row in rcm_rows}
    # A read, not a roll-up: readiness runs on the workspace object the executor
    # then rolls up, and a probe that left its own mutations behind would cost
    # that roll-up its write. See `unconcluded_rows_preview`.
    unconcluded = [
        rcm_id
        for rcm_id in rcm_execution.unconcluded_rows_preview(workspace)
        if rcm_id in scoped
    ]
    if unconcluded:
        return Readiness(
            "missing",
            (
                f"{counted(len(unconcluded), 'RCM row')} "
                f"{verb(len(unconcluded), 'has', 'have')} reached no conclusion",
            ),
            details={"artifact_count": len(rcm_rows), "unconcluded": len(unconcluded)},
        )
    return Readiness("satisfied", details={"artifact_count": len(rcm_rows)})


def _results_rolled_up() -> Capability:
    return Capability(
        "results.rolled_up",
        "rollup",
        "Results and observations",
        "rollup",
        audit_workflow.dependencies("results.rolled_up"),
        _rollup_ready,
        _single("rollup", "Roll up RCM results"),
        invalidate_on=("execution",),
        produces=("observation",),
        # Its readiness reads the rows in scope, so a run naming rows rolls
        # them up rather than leaving them for a scoped run to skip; and the
        # answers, so a run naming a register raises its observations.
        accepts_refs=("rcm", "requirement_register"),
    )


_BUILDERS = {
    "fieldwork.executed": _fieldwork_executed,
    "results.rolled_up": _results_rolled_up,
}


def capabilities() -> tuple[Capability, ...]:
    """Return this group's capability declarations in authoritative order."""

    return tuple(_BUILDERS[capability_id]() for capability_id in CAPABILITY_IDS)
