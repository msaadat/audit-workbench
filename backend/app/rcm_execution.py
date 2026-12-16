"""Deterministic RCM coverage, result roll-up, observations, and completion gates.

A test is one durable record with one source, so this module folds test results
straight into the RCM row that links them. There is no intermediate planned-test
layer and nothing to reconcile between a plan and its execution.
"""

from __future__ import annotations

import copy
import uuid
from collections.abc import Mapping
from dataclasses import dataclass

from . import (
    analysis_promotion,
    artifact_provenance,
    control_gaps,
    column_coverage,
    criteria,
    cycle_vouching,
    data_test_redundancy,
    data_tests,
    doc_tests,
    requirement_registers,
)
from .evidence import normalize_anchor
from .workspace_transactions import canonical_sha1, material_projection
from .workspaces import TERMINAL_TEST_STATUSES, Workspace
from .text import counted, relevance_tokens

# A document test of this kind asks whether the documentation *describes* a
# control. That is design inquiry: it can establish that a policy exists and
# never that the population complies with it.
_DESIGN_INQUIRY_VARIANTS = frozenset({"qa"})
# Distinct words of a requirement that an executed test must name before the
# requirement counts as covered. One shared word is coincidence, two is a
# subject.
MIN_COVERAGE_TOKEN_MATCH = 2
# Carried by the tokenizer because they are long enough to look like content.
# Harmless when ranking, where noise cancels; not harmless against a threshold,
# where "are" alone can make a requirement look covered.
_EMPTY_WORDS = frozenset(
    {"and", "are", "for", "from", "not", "that", "the", "their", "them", "this", "with"}
)


# The statuses a test rests at, and the same set under both of its names: a
# document test resting at one has a durable result, and a phase gate reading
# "this test is finished" is asking that question. Two copies of it lived here
# and in `engagement_progress`, which is how the three readings of "has this
# test run" drifted apart in the first place.
_DURABLE_DOC_TEST_STATUSES = TERMINAL_TEST_STATUSES
# The auditor's control-level disposition is the authoritative conclusion for
# completion gates. The explanatory free-text note remains useful workpaper
# context, but it is not required to close a test.
CONCLUDED_CONTROL_CONCLUSIONS = frozenset({
    "effective",
    "partially_effective",
    "ineffective",
    "not_applicable",
    # A row's own: a risk with no control is concluded on by saying so.
    control_gaps.CONCLUSION,
})


@dataclass(frozen=True)
class DocumentTestIndex:
    """One request-local, fully hydrated view of the document-test worklist."""

    tests: tuple[dict, ...]
    by_rcm_id: dict[str, tuple[dict, ...]]
    summaries: tuple[dict, ...]


def document_test_index(workspace: Workspace) -> DocumentTestIndex:
    """Load document tests once and group them by their linked RCM row.

    The index deliberately lives only for the current calculation. Durable
    document-test mutations write their own files, so rebuilding it for each
    request keeps status surfaces current without cache invalidation state.

    The tests are the index's own copies. `rollup` marks its derived status
    and summary onto them in memory — and, when persisting, writes them back —
    and `completion` then reads that marked-up state; inside a read-only cache
    scope `load_test` hands out the shared record, which the roll-up must not
    write on. One copy per test here is what keeps a roll-up's projection from
    answering, through the cache, a readiness probe that asked what is stored.
    """
    summaries = tuple(doc_tests.list_tests(workspace))
    tests = tuple(
        copy.deepcopy(doc_tests.load_test(workspace, item["id"])) for item in summaries
    )
    grouped: dict[str, list[dict]] = {}
    for test in tests:
        rcm_id = str(test.get("rcm_id") or "")
        if rcm_id:
            grouped.setdefault(rcm_id, []).append(test)
    return DocumentTestIndex(
        tests=tests,
        by_rcm_id={rcm_id: tuple(items) for rcm_id, items in grouped.items()},
        summaries=summaries,
    )


def _tests(
    workspace: Workspace,
    rcm_id: str,
    document_tests: DocumentTestIndex | None = None,
) -> list[dict]:
    """Every durable test linked to one RCM row, in a stable order."""
    tests = [
        {"kind": "datatest", "id": item["id"], "item": item}
        for item in workspace.data_tests
        if item.get("rcm_id") == rcm_id
    ]
    tests.extend(
        {"kind": "doctest", "id": item["id"], "item": item}
        for item in (
            document_tests or document_test_index(workspace)
        ).by_rcm_id.get(rcm_id, ())
    )
    return sorted(tests, key=lambda test: (test["kind"], test["id"]))


def _specified(test: dict) -> bool:
    """Whether a test has an executable specification yet."""
    item = test["item"]
    if item.get("status") == "draft":
        return False
    return bool(item.get("engine")) if test["kind"] == "datatest" else bool(item.get("kind"))


def doc_test_auditor_concluded(test: dict) -> bool:
    """Whether an auditor has explicitly concluded this Document Test.

    An auditor may conclude a Document Test even when it could not execute
    (for example, after clearing an evidence request or recording a scope
    limitation). Such a test is settled for specification and fieldwork:
    ``tests.specified`` must not overwrite it and ``fieldwork.executed`` must
    not re-schedule or report it as an evidence blocker, while
    :func:`doc_test_has_durable_result` still tracks whether it actually ran.
    """
    return (
        str(test.get("control_conclusion_source") or "none") == "auditor"
        and str(test.get("control_conclusion") or "no_conclusion") != "no_conclusion"
    )


def _executable(test: dict) -> bool:
    if test["kind"] != "doctest":
        return _specified(test)
    item = test["item"]
    # Preserve auditor-completed historical work even when its older definition
    # predates the stronger runner preflight metadata, and never mark an
    # auditor-concluded test unexecutable so ``tests.specified`` does not
    # overwrite it after evidence requests are cleared.
    return (
        item.get("status") in _DURABLE_DOC_TEST_STATUSES
        or doc_test_auditor_concluded(item)
        or doc_tests.evidence_blocked(item)
        or not doc_tests.execution_issues(item)
    )


def _doc_test_items_current(test: dict) -> bool:
    """Whether every item of a Document Test carries a current execution."""
    return bool(test.get("items")) and all(
        doc_tests.item_execution_current(test, item)
        for item in test.get("items") or []
    )


def doc_test_has_durable_result(test: dict) -> bool:
    """Whether a Document Test has actually been executed.

    Takes a *loaded* test — `doc_tests.load_test`, or `DocumentTestIndex.tests`.
    A `list_tests` summary carries a status and `state_counts` but no ``items``,
    and cannot answer this: a cycle test's result is only ever its items, so a
    summary reads as never executed however much work it has behind it.

    A cycle test is answered by its items alone: its status is a label the
    planner writes, and ``blocked`` in particular says the runner could not
    start, which is the opposite of a result. A classic test is answered by
    either its items or a terminal status, because auditor-completed historical
    work predates the item-level execution record and must not be read as unrun.

    The one definition of "this test has a result", shared by the execution
    manifest, the roll-up, and the engagement record. It was written out inline
    in the first two and paraphrased as a status test in the third, where
    ``blocked`` fell on the executed side of the line and three tests the runner
    had refused to start reported an engagement's fieldwork as done.
    """
    if doc_tests.is_cycle_test(test):
        return _doc_test_items_current(test)
    return (
        test.get("status") in _DURABLE_DOC_TEST_STATUSES
        or _doc_test_items_current(test)
    )


def data_test_has_durable_result(test: dict) -> bool:
    """Whether a Data Test has actually been executed.

    The run that produced the result, never the status beside it: `coverage`
    reports a ``completed`` data test with no ``last_run`` as
    ``completed_without_durable_result``, which is a defect it names rather than
    a result it accepts.
    """
    return bool(test.get("last_run"))


def awaits_execution(test: dict) -> bool:
    """Whether a fieldwork run would still execute this test.

    The same line `fieldwork.executed` draws between pending work and work that
    is waiting on somebody: a specified, executable test with no durable result
    is the run's to perform, unless it is blocked on evidence or is a Document
    Test the runner already handed to review. Takes the ``{kind, item}`` form
    :func:`_tests` returns.
    """
    item = test["item"]
    if not _specified(test) or not _executable(test):
        return False
    has_result = (
        data_test_has_durable_result(item)
        if test["kind"] == "datatest"
        else doc_test_has_durable_result(item)
    )
    if has_result or item.get("status") == "blocked":
        return False
    if test["kind"] == "doctest" and doc_test_auditor_concluded(item):
        return False
    return not (test["kind"] == "doctest" and item.get("status") == "review_required")


def test_manifest(
    workspace: Workspace, document_tests: DocumentTestIndex | None = None
) -> list[dict]:
    """Build a bounded, model-safe view of every RCM row's linked tests.

    The manifest carries plan specifications and artifact metadata only; it never
    includes table rows or document text. It records whether a test has a durable
    result rather than merely whether a definition exists.

    ``document_tests`` is an index the caller already built for this read; the
    engagement record passes its own so one draw lists the register once.
    """
    manifest = []
    document_tests = document_tests or document_test_index(workspace)
    for row in workspace.rcm:
        for test in _tests(workspace, row["id"], document_tests):
            item = test["item"]
            if test["kind"] == "datatest":
                has_result = data_test_has_durable_result(item)
                result_stale = data_tests.result_stale(workspace, item)
                auditor_concluded = False
            else:
                has_result = doc_test_has_durable_result(item)
                result_stale = False
                auditor_concluded = doc_test_auditor_concluded(item)
            manifest.append({
                "rcm_id": row["id"],
                "rcm_risk": str(row.get("risk") or ""),
                "risk_rating": str(row.get("risk_rating") or ""),
                "kind": test["kind"],
                "test_id": test["id"],
                "title": str(item.get("title") or ""),
                "objective": str(item.get("objective") or ""),
                "criteria": str(item.get("criteria") or ""),
                "steps": list(item.get("steps") or []),
                "test_kind": str(item.get("kind") or ""),
                "requirement_refs": list(item.get("requirement_refs") or []),
                "procedure_key": str(item.get("procedure_key") or ""),
                "definition": dict(item.get("definition") or {}),
                "coverage": dict(item.get("coverage") or {}),
                "assurance_scope": doc_tests.assurance_scope(item) or "",
                "status": str(item.get("status") or ""),
                "created_by": str(item.get("created_by") or ""),
                "specified": _specified(test),
                "has_durable_result": has_result,
                "auditor_concluded": auditor_concluded,
                "executable": _executable(test),
                "workflow_parent_sha1": item.get("workflow_parent_sha1"),
                "result_stale": result_stale,
                **(
                    {"execution_issues": doc_tests.execution_issues(item)}
                    if test["kind"] == "doctest" else {}
                ),
                **(
                    {"engine": str(item.get("engine") or "")}
                    if test["kind"] == "datatest" else {}
                ),
            })
    return manifest


def coverage(
    workspace: Workspace,
    *,
    document_tests: DocumentTestIndex | None = None,
) -> dict:
    test_index = document_tests or document_test_index(workspace)
    rows_without_tests = []
    unspecified_tests = []
    invalid_test_parents = []
    high_risks_without_executable_work = []
    completed_without_durable_result = []
    inconsistent_conclusions = []
    known_rows = {row["id"] for row in workspace.rcm}

    for row in workspace.rcm:
        tests = _tests(workspace, row["id"], test_index)
        if not tests:
            rows_without_tests.append(row["id"])
        usable = False
        for test in tests:
            item = test["item"]
            if not _specified(test):
                unspecified_tests.append({"rcm_id": row["id"], "test_id": test["id"]})
            if item.get("status") not in {"blocked", "draft"}:
                usable = True
            if str(item.get("status") or "").startswith("completed"):
                missing_result = (
                    not item.get("last_run")
                    if test["kind"] == "datatest"
                    else item.get("status") != "completed"
                    and not str(item.get("status") or "").startswith("completed")
                )
                if missing_result:
                    completed_without_durable_result.append(
                        {"rcm_id": row["id"], "test_id": test["id"]}
                    )
            # An open exception genuinely contradicts "effective". A recorded
            # scope limitation does not — disclosing the boundary a conclusion
            # was reached within is what the field is for, and flagging it made
            # the auditor who documented their scope look worse than the one who
            # left it blank.
            if (
                item.get("control_conclusion") == "effective"
                and int(item.get("open_exception_count") or 0) > 0
            ):
                inconsistent_conclusions.append(
                    {
                        "rcm_id": row["id"],
                        "test_id": test["id"],
                        "reason": "Effective conclusion conflicts with open exceptions.",
                    }
                )
        if row.get("risk_rating") in {"high", "critical"} and tests and not usable:
            high_risks_without_executable_work.append(row["id"])

    for item in [*workspace.data_tests, *test_index.tests]:
        rcm_id = item.get("rcm_id")
        # An unlinked test is exploration or standalone document work, not a
        # coverage defect. Only a link that does not resolve is.
        if rcm_id and rcm_id not in known_rows:
            invalid_test_parents.append(
                {"id": item.get("id"), "reason": "Linked RCM row does not exist."}
            )

    issues = (
        len(rows_without_tests)
        + len(unspecified_tests)
        + len(invalid_test_parents)
        + len(high_risks_without_executable_work)
        + len(completed_without_durable_result)
        + len(inconsistent_conclusions)
    )
    return {
        "ok": issues == 0,
        "issue_count": issues,
        "rows_without_tests": rows_without_tests,
        "unspecified_tests": unspecified_tests,
        "invalid_test_parents": invalid_test_parents,
        "high_risks_without_executable_work": high_risks_without_executable_work,
        "completed_without_durable_result": completed_without_durable_result,
        "inconsistent_conclusions": inconsistent_conclusions,
    }


def _observation(
    workspace: Workspace,
    *,
    rcm_id: str,
    test_id: str,
    execution_ref: str,
    exception_count: int,
    classification: str,
    summary: str,
    observation_key: str | None = None,
    details: dict | None = None,
    evidence_refs: list[dict] | None = None,
    outcome: str | None = None,
    rcm_semantic_id: str | None = None,
    criterion_ref: str | None = None,
) -> dict:
    # Where the caller knows what was decided about these exceptions, that is
    # the outcome. Only a caller with no disposition layer falls back to reading
    # it off the count, which cannot tell "nobody has looked" from "looked and
    # confirmed".
    outcome = outcome or ("exception" if exception_count else "needs_manual_check")
    key = observation_key or execution_ref
    existing = next(
        (
            item
            for item in workspace.observations
            if str(item.get("observation_key") or item.get("execution_ref") or "")
            == key
        ),
        None,
    )
    # Data Tests retain only their current durable result. Older workspaces may
    # still point an observation at the pre-current result ID, which otherwise
    # makes a read-only rollup project the same test result as a second
    # observation. Reuse that test's observation and refresh its reference.
    if execution_ref.startswith(f"datatest:{test_id}:"):
        matches = [
            item
            for item in workspace.observations
            if item.get("rcm_id") == rcm_id
            and item.get("test_id") == test_id
            and str(item.get("execution_ref") or "").startswith(
                f"datatest:{test_id}:"
            )
        ]
        if matches:
            existing = existing or matches[0]
            if len(matches) > 1:
                duplicate_ids = {id(item) for item in matches if item is not existing}
                workspace.observations[:] = [
                    item for item in workspace.observations if id(item) not in duplicate_ids
                ]
    if existing is None:
        existing = {
            "id": f"OBS-{uuid.uuid4().hex[:10].upper()}",
            # The typed criterion beside the bare row id (framework 4c). Only
            # a new observation is given one: adding it to every stored one
            # would change their hashes; ``criteria.observation_ref`` reads
            # either.
            "criterion_ref": criterion_ref or (criteria.ref("rcm", rcm_id) if rcm_id else ""),
            "rcm_id": rcm_id,
            "test_id": test_id,
            "execution_ref": execution_ref,
            "observation_key": key,
            "exception_count": exception_count,
            "summary": summary,
            "classification": classification,
            "outcome": outcome,
            "created": workspace._updated_now(),
            "updated": workspace._updated_now(),
        }
        workspace.observations.append(existing)
    else:
        existing.update(
            execution_ref=execution_ref,
            exception_count=exception_count,
            summary=summary,
            classification=classification,
            outcome=outcome,
            updated=workspace._updated_now(),
        )
    existing["observation_key"] = key
    # The row's semantic identity travels with the observation so a finding
    # drafted from it still resolves a process after the matrix is regenerated
    # under new row ids.
    if rcm_semantic_id:
        existing["rcm_semantic_id"] = str(rcm_semantic_id)
    if details:
        existing.update(details)
    if evidence_refs is not None:
        existing["evidence_refs"] = list(evidence_refs)
    return existing


def _raised_under(criterion: criteria.Item) -> dict:
    """What an observation records of the criterion it was raised under: the
    typed ref, and — for an RCM row — the bare id and the semantic id that
    survives a regenerated matrix."""
    return {
        "rcm_id": criterion.id if criterion.kind == "rcm" else "",
        "rcm_semantic_id": criterion.semantic_id,
        "criterion_ref": criterion.ref,
    }


#: An observation raised from a requirement's answer, not a test's result.
ANSWER_CLASSIFICATION = "answer"
#: One raised from a gap assessment's verdict that the policies do not cover
#: a requirement, or cover it in part.
DESIGN_GAP_CLASSIFICATION = "design_gap"
REGISTER_CLASSIFICATIONS = frozenset({ANSWER_CLASSIFICATION, DESIGN_GAP_CLASSIFICATION})


def _answer_anchor(source_kind: str, source_id: str, source_sha1: str | None, **fields) -> dict:
    """An anchor with an id derived from what it points at, so refreshing an
    observation's evidence on every roll-up is not a change."""

    identity = f"{source_kind}:{source_id}:{fields.get('field') or ''}"
    return normalize_anchor({
        "id": "EV-" + canonical_sha1(identity)[:10].upper(),
        "source_kind": source_kind,
        "source_id": source_id,
        "source_sha1": source_sha1,
        **fields,
    })


def _answer_evidence(
    workspace: Workspace, answer_id: str, material: Mapping, sha1: str
) -> list[dict]:
    """The answer itself, then each document named as its support."""

    anchors = [_answer_anchor(
        requirement_registers.ANSWER_KIND, answer_id, sha1,
        item_id=material["item_id"], field=material["column_id"],
        excerpt=str(material.get("note") or "")[:500],
    )]
    documents = {str(document.get("id")): document for document in workspace.documents}
    for support in material.get("support") or ():
        kind, _, source_id = str(support).partition(":")
        document = documents.get(source_id.split("#", 1)[0]) if kind == "document" else None
        if document is not None:
            anchors.append(_answer_anchor("document", str(document["id"]), document.get("sha1")))
    return anchors


def _answer_summary(material: Mapping) -> str:
    requirement = str(material.get("requirement") or "").strip().rstrip(".")
    note = str(material.get("note") or "").strip()
    value = str(material.get("value") or "")
    label = requirement_registers.VALUE_LABELS.get(value, value)
    text = (
        f"{material.get('column') or 'Answer'}: {label} — "
        f"{requirement or 'requirement ' + str(material.get('item_id'))}."
    )
    return f"{text} {note}" if note else text


def sync_answer_observations(workspace: Workspace) -> None:
    """Raise an observation from every register result that records an
    exception standing today.

    A checklist answered "No" is the exception: the person who answered it
    performed the procedure, and the answer is its result. A gap assessment's
    "not found" or "partly covered" is one too, of design: the named policies
    do not require what the regulation does. Each is an observation keyed by
    the cell's ``answer:`` reference, raised under the requirement, citing
    the cell and the documents named beside it (``classification`` says
    which: ``answer`` or ``design_gap``). A result changed to met, cleared,
    gone stale, or whose requirement or register is gone leaves its
    observation ``resolved``, as a ruled data-test exception does.
    """

    active: set[str] = set()
    for record in requirement_registers.registers(workspace):
        for item, column, cell in requirement_registers.standing_exceptions(workspace, record):
            criterion_ref = criteria.ref(
                requirement_registers.CRITERIA_KIND, f"{record['id']}/{item['id']}"
            )
            answer_ref = requirement_registers.answer_ref(record["id"], item["id"], column["id"])
            answer_id = answer_ref.partition(":")[2]
            material = requirement_registers.answer_material(record, item, column, cell)
            sha1 = canonical_sha1(material)
            active.add(answer_ref)
            gap = requirement_registers.is_gap(column)
            _observation(
                workspace,
                rcm_id="",
                test_id="",
                criterion_ref=criterion_ref,
                execution_ref=answer_ref,
                observation_key=answer_ref,
                exception_count=1,
                classification=DESIGN_GAP_CLASSIFICATION if gap else ANSWER_CLASSIFICATION,
                summary=_answer_summary(material),
                outcome="exception",
                evidence_refs=_answer_evidence(workspace, answer_id, material, sha1),
                details={
                    "answer": {
                        "register_id": record["id"],
                        "item_id": item["id"],
                        "column_id": column["id"],
                        "value": material["value"],
                        "state": material["state"],
                        "by": material["by"],
                        "answer_sha1": sha1,
                        **({"assessment": requirement_registers.GAP_KIND} if gap else {}),
                    },
                },
            )
    for observation in workspace.observations:
        if (
            observation.get("classification") in REGISTER_CLASSIFICATIONS
            and str(observation.get("observation_key") or "") not in active
            and observation.get("outcome") != "resolved"
        ):
            observation.update(outcome="resolved", updated=workspace._updated_now())


def answer_observations_current(workspace: Workspace) -> bool:
    """Whether the stored observations already say what every register
    result does: one open observation per standing exception, at the cell's
    hash, and none open for a cell that no longer is one."""

    expected: dict[str, str] = {}
    for record in requirement_registers.registers(workspace):
        for item, column, cell in requirement_registers.standing_exceptions(workspace, record):
            material = requirement_registers.answer_material(record, item, column, cell)
            expected[
                requirement_registers.answer_ref(record["id"], item["id"], column["id"])
            ] = canonical_sha1(material)
    stored = {
        str(observation.get("observation_key") or ""): str(
            (observation.get("answer") or {}).get("answer_sha1") or ""
        )
        for observation in workspace.observations
        if observation.get("classification") in REGISTER_CLASSIFICATIONS
        and observation.get("outcome") != "resolved"
    }
    return stored == expected


#: One raised from a matrix row whose risk has no control.
CONTROL_GAP_CLASSIFICATION = control_gaps.CLASSIFICATION


def _control_gap_summary(row: Mapping) -> str:
    risk = str(row.get("risk") or "").strip().rstrip(".")
    return f"No control identified — {risk or 'risk ' + str(row.get('id'))}."


def _sync_control_gap(workspace: Workspace, row: dict) -> dict | None:
    """Raise, refresh or resolve the observation a risk with no control is.

    The row is its own procedure's result, as a register's answer is: the
    planning basis was read for a control over the risk and showed none. The
    observation is keyed by ``control_gap:<row id>``, cites the gap's hash,
    and is resolved once the row names a control. Returns it while it stands.
    """

    key = control_gaps.ref(str(row["id"]))
    if not control_gaps.no_control(row):
        for observation in workspace.observations:
            if (
                str(observation.get("observation_key") or "") == key
                and observation.get("outcome") != "resolved"
            ):
                observation.update(outcome="resolved", updated=workspace._updated_now())
        return None
    gap = control_gaps.material(row)
    sha1 = canonical_sha1(gap)
    return _observation(
        workspace,
        rcm_id=str(row["id"]),
        test_id="",
        execution_ref=key,
        observation_key=key,
        exception_count=1,
        classification=CONTROL_GAP_CLASSIFICATION,
        summary=_control_gap_summary(row),
        outcome="exception",
        evidence_refs=[_answer_anchor(
            control_gaps.KIND, str(row["id"]), sha1,
            excerpt=str(row.get("risk") or "")[:500],
        )],
        rcm_semantic_id=row.get("semantic_id"),
        criterion_ref=criteria.ref("rcm", str(row["id"])),
        details={"control_gap": {"rcm_id": str(row["id"]), "gap_sha1": sha1}},
    )


def _cover_with_control_gap(workspace: Workspace, row_id: str, gap: dict | None) -> int:
    """Fold a row's test exceptions into the finding on its missing control.

    With no control, what the row's tests flagged is the risk occurring, and
    that is the gap's condition, not a second finding saying a control
    failed: each exception observation on the row is ``covered_by`` the gap's,
    so finding expansion skips it and the gap's finding stands on its test.
    A mark the gap left behind is cleared once the row has a control again.
    Runs after the duplicate-test marks, which it overrides on such a row.
    """

    gap_id = str((gap or {}).get("id") or "")
    gap_ids = _control_gap_ids(workspace)
    for observation in workspace.observations:
        if (
            str(observation.get("rcm_id") or "") != str(row_id)
            or observation.get("classification") == CONTROL_GAP_CLASSIFICATION
        ):
            continue
        if gap_id and observation.get("outcome") == "exception":
            if observation.get("covered_by") != gap_id:
                observation["covered_by"] = gap_id
                observation["updated"] = workspace._updated_now()
        elif str(observation.get("covered_by") or "") in gap_ids:
            observation.pop("covered_by", None)
            observation["updated"] = workspace._updated_now()
    return sum(
        1 for observation in workspace.observations
        if str(observation.get("rcm_id") or "") == str(row_id) and observation.get("covered_by")
    )


def _control_gap_ids(workspace: Workspace) -> set[str]:
    return {
        str(item.get("id"))
        for item in workspace.observations
        if item.get("classification") == CONTROL_GAP_CLASSIFICATION
    }


def control_gap_observations_current(workspace: Workspace, row_ids: set[str] | None = None) -> bool:
    """Whether the stored observations already say what the matrix does: one
    open observation per row with no control, at the gap's hash, and none open
    for a row that has one or is gone. ``row_ids`` narrows it to those rows."""

    rows = [
        row for row in workspace.rcm
        if row.get("id") and (row_ids is None or str(row["id"]) in row_ids)
    ]
    expected = {
        control_gaps.ref(str(row["id"])): canonical_sha1(control_gaps.material(row))
        for row in control_gaps.gap_rows(rows)
    }
    stored = {
        str(observation.get("observation_key") or ""): str(
            (observation.get("control_gap") or {}).get("gap_sha1") or ""
        )
        for observation in workspace.observations
        if observation.get("classification") == CONTROL_GAP_CLASSIFICATION
        and observation.get("outcome") != "resolved"
        and (row_ids is None or str(observation.get("rcm_id") or "") in row_ids)
    }
    return stored == expected


def _rollup_datatest(
    workspace: Workspace, criterion: criteria.Item, item: dict
) -> tuple[str, int, int, int]:
    """Fold one Data Test's latest run into its own record."""
    last_run = item.get("last_run")
    exceptions = int((last_run or {}).get("exception_count") or 0)
    # What still stands after the rulings, not simply what the run turned up.
    open_exceptions = data_tests.open_exception_count(item)
    executed = 0
    if last_run:
        executed = 1
        run = data_tests.load_result(workspace, item["id"], last_run["id"])
        if exceptions or not run.get("semantic_valid"):
            suggestion = (
                "invalid_test_or_result"
                if not run.get("semantic_valid")
                else "screening_follow_up"
                if any("Screening result" in issue for issue in run.get("semantic_issues") or [])
                else "draft_finding_candidate"
            )
            _observation(
                workspace,
                **_raised_under(criterion),
                test_id=item["id"],
                execution_ref=f"datatest:{item['id']}:{last_run['id']}",
                exception_count=exceptions,
                classification=suggestion,
                summary=run.get("verdict_text") or item["title"],
                # An exception every ruling has accepted is no longer a finding
                # candidate. Saying so here is what stops the drafting workflow
                # re-raising work an auditor has already closed.
                outcome=(
                    "resolved"
                    if exceptions and not open_exceptions
                    else "exception"
                    if open_exceptions
                    else "needs_manual_check"
                ),
            )
    status = str(item.get("status") or "draft")
    return status, exceptions, open_exceptions, executed


def _cycle_observation_evidence(item: dict) -> list[dict]:
    """Citation-complete evidence for one tested item, without copying results."""

    anchors: dict[tuple[str, str, int | None, str | None], dict] = {}
    results = item.get("result_by_assertion") or {}
    exceptional = {
        key: result
        for key, result in results.items()
        if result.get("verdict") != "match"
    } or results
    for assertion_key, result in exceptional.items():
        for raw in result.get("evidence_refs") or []:
            anchor = normalize_anchor(
                {
                    **raw,
                    "item_id": item.get("id"),
                    "field": assertion_key,
                },
                require_hash=True,
            )
            identity = (
                str(anchor["source_kind"]),
                str(anchor["source_id"]),
                anchor.get("page"),
                anchor.get("field"),
            )
            anchors[identity] = anchor
    return list(anchors.values())


def _sync_cycle_observations(
    workspace: Workspace,
    criterion: criteria.Item,
    test: dict,
    rollup: dict,
) -> int:
    """Maintain one current observation per auditor-dispositioned cycle item."""

    definition_sha1 = cycle_vouching.cycle_definition_sha1(test)
    assertion_labels = {
        str(assertion["key"]): str(assertion.get("label") or assertion["key"])
        for assertion in (test.get("definition") or {}).get("assertions") or []
    }
    active_keys: set[str] = set()
    for cycle_item in test.get("items") or []:
        if not (
            doc_tests.item_execution_current(test, cycle_item)
            and doc_tests.item_disposition_current(test, cycle_item)
            and (cycle_item.get("disposition") or {}).get("state") == "exception"
        ):
            continue
        item_id = str(cycle_item["id"])
        observation_key = f"doctest:{test['id']}:item:{item_id}"
        active_keys.add(observation_key)
        # The assertions the test's requirement asks for, not the whole cycle:
        # the observation is an exception to this control.
        results = cycle_vouching.scoped_results(
            cycle_item, cycle_vouching.assertion_scope_of(test)
        )
        diagnostic_keys = [
            key for key, result in results.items() if result.get("verdict") != "match"
        ]
        labels = [assertion_labels.get(str(key), str(key)) for key in diagnostic_keys]
        summary = (
            f"{rollup['assurance_label']} identified an auditor-dispositioned "
            f"exception in one tested item. Diagnostic assertions: "
            + (", ".join(labels) if labels else "none; see the item-specific evidence")
            + ". This observation does not project beyond that tested item."
        )
        _observation(
            workspace,
            **_raised_under(criterion),
            test_id=test["id"],
            execution_ref=f"doctest:{test['id']}",
            observation_key=observation_key,
            exception_count=1,
            classification="draft_finding_candidate",
            summary=summary,
            evidence_refs=_cycle_observation_evidence(cycle_item),
            details={
                "cycle_item_id": item_id,
                "assurance_scope": rollup["assurance_scope"],
                "definition_sha1": definition_sha1,
                "evaluation_result_sha1": (cycle_item.get("evaluation") or {}).get(
                    "result_sha1"
                ),
                "evaluation_state": (cycle_item.get("evaluation") or {}).get("state"),
                "disposition_state": "exception",
                "assertion_keys": list(diagnostic_keys),
                "assertion_mismatch_count": sum(
                    result.get("verdict") == "mismatch" for result in results.values()
                ),
            },
        )
    for observation in workspace.observations:
        if (
            observation.get("test_id") == test.get("id")
            and observation.get("cycle_item_id")
            and str(observation.get("observation_key") or "") not in active_keys
        ):
            observation.update(
                exception_count=0,
                outcome="needs_manual_check",
                classification="stale_cycle_disposition",
                summary=(
                    "The prior Cycle vouch exception is no longer current; rerun or "
                    "re-disposition the item before using it downstream."
                ),
                updated=workspace._updated_now(),
            )
    return len(active_keys)


def test_exceptions(kind: str, item: Mapping) -> int:
    """The exceptions a test's latest result holds, as the roll-up counts them
    (``_rollup_datatest`` / ``_rollup_doctest``), read without raising or
    syncing any observation."""

    if kind == "datatest":
        return int((item.get("last_run") or {}).get("exception_count") or 0)
    rollup = doc_tests.result_rollup(item)
    if doc_tests.is_cycle_test(item):
        return int(rollup["exception_items"])
    return int(rollup["exceptions"] + rollup["mismatched"])


def _rollup_doctest(
    workspace: Workspace, criterion: criteria.Item, item: dict
) -> tuple[str, int, int, int, list]:
    rollup = doc_tests.result_rollup(item)
    status = str(item.get("status") or "draft")
    # A deterministic mismatch is an evaluation result, not an auditor-owned
    # exception disposition.  Cycle tests keep those concepts separate all the
    # way through the rollup; downstream Phase 7 work can enrich the assurance
    # presentation without reviving the old double count.
    cycle = doc_tests.is_cycle_test(item)
    exceptions = int(
        rollup["exception_items"]
        if cycle
        else rollup["exceptions"] + rollup["mismatched"]
    )
    open_exceptions = 0
    current_items = _doc_test_items_current(item)
    executed = int(doc_test_has_durable_result(item))
    if cycle and current_items and not all(
        doc_tests.item_disposition_current(item, test_item)
        for test_item in item.get("items") or []
    ):
        status = "review_required"
    evidence_refs = [
        anchor
        for test_item in item.get("items") or []
        for anchor in test_item.get("evidence_refs") or []
    ]
    if cycle:
        open_exceptions = _sync_cycle_observations(
            workspace, criterion, item, rollup
        )
    elif exceptions:
        observation = _observation(
            workspace,
            **_raised_under(criterion),
            test_id=item["id"],
            execution_ref=f"doctest:{item['id']}",
            exception_count=exceptions,
            classification="draft_finding_candidate",
            summary=f"{counted(exceptions, 'document-test exception or mismatch result')}.",
        )
        if observation.get("outcome") == "exception":
            open_exceptions = exceptions
    if status == "completed":
        status = (
            "completed_with_exception" if exceptions else "completed_no_exception"
        )
    return status, exceptions, open_exceptions, executed, evidence_refs


def _evidence_ceiling(row: dict, test_rollups: list[dict]) -> str:
    """Why this row's evidence cannot support ``effective``, or an empty string.

    One invariant: a conclusion may never be stronger than the evidence class
    behind it. Two ways a row breaks it, both observed in the same engagement —
    a critical vendor-integrity row concluded from documentation inquiry alone,
    and a vendor-master row that reached "effective" on two tests checking that
    IDs were unique and status values spelled correctly, while the requirement
    naming bank-account changes went untested underneath.

    The remedy is a downgrade with a stated scope limitation, never a hard
    failure: the tests that did run are real evidence for what they covered.
    """
    contributing = [item for item in test_rollups if item["conclusion_eligible"]]
    if not contributing:
        return ""
    if all(item["variant"] in _DESIGN_INQUIRY_VARIANTS for item in contributing):
        return (
            "Every test contributing to this conclusion asks whether the "
            "documentation describes the control. Design inquiry cannot "
            "establish that the population complies with it."
        )
    executed = set().union(
        *(set(item["subject_tokens"]) for item in contributing), set()
    ) - _EMPTY_WORDS
    # A transaction_cycle attribute declares its evidence through the registry
    # contract, and the cycle evaluator checks the comparisons that contract
    # names. Its coverage is established structurally, so matching its wording
    # against a test title decides nothing and only caps rows that were in fact
    # vouched.
    vouched = any(item["variant"] == "cycle_vouch" for item in contributing)
    attributes = [
        attribute
        for attribute in row.get("control_attributes") or []
        if isinstance(attribute, dict)
        and not (vouched and attribute.get("evidence_kind") == "transaction_cycle")
    ]
    # What this detects is *selective* testing: a row that decomposed its
    # control into several requirements and then evidenced only some of them.
    # A single-attribute row cannot be selectively tested, and comparing one
    # requirement's wording against one test's title is not a measurement — it
    # caps rows whose evidence is real and whose phrasing merely differs.
    if len(attributes) < 2:
        return ""
    wording = [
        relevance_tokens(attribute.get("requirement")) - _EMPTY_WORDS
        for attribute in attributes
    ]
    # What makes each requirement different from its siblings. A row about
    # vendor master data has "vendor" in every attribute, so matching on it
    # says only that the tests were about vendors — the question is whether
    # anything executed named *bank account changes*, and the shared words are
    # exactly what hides that.
    shared = set.intersection(*wording)
    uncovered = [
        str(attribute.get("key") or attribute.get("requirement") or "")
        for attribute, tokens in zip(attributes, wording)
        if len((tokens - shared) & executed) < MIN_COVERAGE_TOKEN_MATCH
    ]
    if uncovered:
        return (
            "No executed test names the subject of "
            f"{counted(len(uncovered), 'control requirement')}: "
            f"{', '.join(sorted(uncovered))}."
        )
    return ""


def _rollup_test(workspace: Workspace, criterion: criteria.Item, test: dict) -> dict:
    """Recompute one test's outcome from its own durable results."""
    item = test["item"]
    evidence_refs = list(item.get("evidence_refs") or [])
    if test["kind"] == "datatest":
        status, exceptions, open_exceptions, executed = _rollup_datatest(
            workspace, criterion, item
        )
        detailed_rollup: dict = {}
    else:
        detailed_rollup = doc_tests.result_rollup(item)
        status, exceptions, open_exceptions, executed, anchors = _rollup_doctest(
            workspace, criterion, item
        )
        evidence_refs.extend(anchors)
    if not _specified(test):
        status = "draft"

    assurance_scope = detailed_rollup.get("assurance_scope")
    conclusion_eligible = bool(
        detailed_rollup.get("conclusion_eligible", True)
    )
    control_conclusion = (
        str(detailed_rollup.get("control_conclusion") or "no_conclusion")
        if test["kind"] == "doctest"
        else str(item.get("control_conclusion") or "no_conclusion")
    )
    if test["kind"] == "doctest" and doc_tests.is_cycle_test(item):
        result_summary = (
            f"{detailed_rollup['tested_items']} of {counted(detailed_rollup['items'], 'item')} tested; "
            f"{detailed_rollup['failed_items']} failed, "
            f"{detailed_rollup['incomplete_items']} incomplete, "
            f"{detailed_rollup['needs_review_items']} need review; "
            f"{detailed_rollup['assertion_mismatches']} assertion mismatch(es); "
            f"{counted(open_exceptions, 'open item exception')}."
        )
    else:
        result_summary = (
            f"{counted(executed, 'run')}; {counted(exceptions, 'exception result')}, "
            f"{open_exceptions} open."
        )
    item.update(
        status=status,
        exception_count=exceptions,
        open_exception_count=open_exceptions,
        evidence_refs=list(
            {anchor.get("id") or str(anchor): anchor for anchor in evidence_refs}.values()
        ),
        result_summary=result_summary,
        updated=workspace._updated_now(),
    )
    return {
        "test_id": test["id"],
        "kind": test["kind"],
        # The evidence class, not the storage class: `kind` says which store a
        # test lives in, `variant` says what sort of evidence it produced.
        "variant": (
            str(item.get("kind") or "") if test["kind"] == "doctest" else "data"
        ),
        "subject_tokens": sorted(
            relevance_tokens(item.get("title")) | relevance_tokens(item.get("objective"))
        ),
        "title": str(item.get("title") or ""),
        "executed_count": executed,
        "exception_count": exceptions,
        "open_exception_count": open_exceptions,
        "evidence_count": len(item["evidence_refs"]),
        "status": status,
        "result_summary": item["result_summary"],
        "conclusion": item.get("conclusion") or "",
        "control_conclusion": control_conclusion,
        # Who reached it. A conclusion the auditor set by hand is a judgment the
        # roll-up reports rather than revises.
        "control_conclusion_source": str(
            item.get("control_conclusion_source") or "none"
        ),
        "conclusion_eligible": conclusion_eligible,
        "assurance_scope": assurance_scope,
        "assurance_label": detailed_rollup.get("assurance_label"),
        "selection_basis": str(
            (detailed_rollup.get("coverage") or {}).get("selection_basis") or ""
        ),
        "coverage": dict(detailed_rollup.get("coverage") or {}),
        "tested_items": int(detailed_rollup.get("tested_items") or 0),
        "failed_items": int(detailed_rollup.get("failed_items") or 0),
        "incomplete_items": int(detailed_rollup.get("incomplete_items") or 0),
        "needs_review_items": int(
            detailed_rollup.get("needs_review_items")
            or detailed_rollup.get("manual_review")
            or 0
        ),
        "confirmed_items": int(detailed_rollup.get("confirmed_items") or detailed_rollup.get("confirmed") or 0),
        "assertion_mismatches": int(detailed_rollup.get("assertion_mismatches") or 0),
        "scope_limitations": item.get("scope_limitations") or "",
        "finding_refs": item.get("finding_refs") or [],
    }


def _cover_duplicate_observations(
    workspace: Workspace, rcm_id: str, groups: list[list[str]]
) -> int:
    """Mark the observations of a row's duplicate tests as covered by their lead.

    Every test on the row still writes its observation — the roll-up records
    what each test found — but a test that flags exactly the records another
    test on the same row flags has made the same measurement twice, and a
    finding drafted from each would be the same finding twice. The non-lead
    observations carry ``covered_by`` naming the lead's observation; finding
    expansion skips them. The mark is recomputed on every roll-up and cleared
    where it no longer holds, since a duplicate earned last run may not be one
    this run. Returns how many observations are covered.
    """
    by_test = {
        str(item.get("test_id") or ""): item
        for item in workspace.observations
        if str(item.get("rcm_id") or "") == str(rcm_id)
        and not item.get("cycle_item_id")
    }
    covered_by: dict[str, str] = {}
    for group in groups:
        lead = by_test.get(group[0])
        if lead is None:
            continue
        for member in group[1:]:
            if member in by_test:
                covered_by[member] = str(lead["id"])
    for test_id, observation in by_test.items():
        lead_id = covered_by.get(test_id)
        if lead_id and lead_id != str(observation.get("id")):
            if observation.get("covered_by") != lead_id:
                observation["covered_by"] = lead_id
                observation["updated"] = workspace._updated_now()
        elif observation.get("covered_by"):
            observation.pop("covered_by", None)
            observation["updated"] = workspace._updated_now()
    return sum(1 for item in by_test.values() if item.get("covered_by"))


def rollup(
    workspace: Workspace,
    *,
    persist: bool = True,
    rcm_ids: set[str] | None = None,
    document_tests: DocumentTestIndex | None = None,
) -> dict:
    """Recompute RCM outcomes, persisting only material changes.

    Status surfaces call this with ``persist=False`` so GET requests remain
    read-only.  Explicit roll-up commands still persist, but repeated calls do
    not advance the workspace revision when only volatile timestamps changed.
    """
    test_index = document_tests or document_test_index(workspace)
    before_sha1 = canonical_sha1(
        material_projection({
            "rcm": workspace.rcm,
            "observations": workspace.observations,
            "requirement_registers": workspace.requirement_registers,
        })
    )
    # Each observation as it stood, so only those this pass raises or changes
    # are stamped as its work (framework 1c): a save for one changed
    # observation must not re-attribute every other to this roll-up.
    observations_before = {
        str(item.get("id")): canonical_sha1(material_projection(item))
        for item in workspace.observations
    }
    documents_to_write: dict[str, dict] = {}
    rows = []
    selected_rcm_ids = None if rcm_ids is None else set(rcm_ids)
    # Redundancy marks are read once, and only when some row carries more than
    # one data test: a row with one test has nothing to collapse.
    redundancy_marks: dict[str, dict] | None = None
    # Per criterion, over its procedures (framework 4c). The items come from
    # every criteria source in scope — the RCM's rows and every requirement
    # register's items; ``rcm_ids`` scopes a roll-up to rows only.
    procedures = criteria.Tests(workspace, test_index)
    for criterion in criteria.items(workspace, tests=procedures):
        if selected_rcm_ids is not None and not (
            criterion.kind == "rcm" and criterion.id in selected_rcm_ids
        ):
            continue
        provider = criteria.PROVIDERS[criterion.kind]
        record = provider.record(workspace, criterion.id)
        if record is None:
            continue
        tests = [
            {"kind": procedure.kind, "id": procedure.id, "item": procedures.records[procedure.ref]}
            for procedure in criterion.procedures
        ]
        test_rollups = [_rollup_test(workspace, criterion, test) for test in tests]
        for test in tests:
            if test["kind"] == "doctest":
                documents_to_write[test["id"]] = test["item"]
        groups: list[list[str]] = []
        covered_observations = 0
        if criterion.kind == "rcm":
            if sum(test["kind"] == "datatest" for test in tests) > 1:
                if redundancy_marks is None:
                    redundancy_marks = data_test_redundancy.current_marks(workspace)
                groups = data_test_redundancy.row_duplicate_groups(
                    workspace, criterion.id, marks=redundancy_marks
                )
            covered_observations = _cover_duplicate_observations(
                workspace, criterion.id, groups
            )
            covered_observations = _cover_with_control_gap(
                workspace, criterion.id, _sync_control_gap(workspace, record)
            )
        state = criteria.combine(
            criteria.procedure_state(item)
            for item in test_rollups
            if counts_toward_row_conclusion(item)
        )
        # The criterion's tally: how much of the linked work completed, how
        # much of it passed, and what it produced — then the provider's word
        # for the state, which for the RCM is the control conclusion held to
        # its evidence ceiling.
        row_rollup = {
            **_tally(test_rollups),
            # Observations this row keeps but does not draft from, because a
            # duplicate test on the same row already stands for them.
            "covered_observations": covered_observations,
            **provider.conclude(record, state, test_rollups),
            # No findings count here on purpose. A finding names its criteria
            # in ``criteria_refs`` and the criterion does not point back, and
            # findings are added and removed without a roll-up, so a count
            # frozen here would drift from the findings. ``findings.rollups``
            # derives ``by_criterion`` fresh on every read; that is the count
            # to display.
            #
            # No ``review_status`` here either, for the same reason one level
            # down: sign-off is not an execution outcome, and the copy this
            # roll-up used to freeze into the row went unread — every reader
            # takes it from the row itself, where the auditor sets it.
            "test_rollups": test_rollups,
        }
        provider.store(workspace, record, row_rollup)
        rows.append({
            "rcm_id": criterion.id if criterion.kind == "rcm" else None,
            "criterion_ref": criterion.ref,
            **row_rollup,
        })
    # Answers are results too, and only a roll-up over every criterion
    # touches them: one scoped to rows leaves the registers as they stand.
    if selected_rcm_ids is None:
        sync_answer_observations(workspace)
        # A row retired or deleted takes its gap with it.
        present = {str(row.get("id")) for row in workspace.rcm}
        for observation in workspace.observations:
            if (
                observation.get("classification") == CONTROL_GAP_CLASSIFICATION
                and str(observation.get("rcm_id") or "") not in present
                and observation.get("outcome") != "resolved"
            ):
                observation.update(outcome="resolved", updated=workspace._updated_now())
    after_sha1 = canonical_sha1(
        material_projection({
            "rcm": workspace.rcm,
            "observations": workspace.observations,
            "requirement_registers": workspace.requirement_registers,
        })
    )
    if persist and after_sha1 != before_sha1:
        _stamp_observations(workspace, observations_before)
        # Document Tests are separate files, so their recomputed outcome is
        # written back explicitly rather than riding the workspace save. The
        # single coordinated revision bump is the workspace save below.
        for test in documents_to_write.values():
            doc_tests.write_test(workspace, test)
        workspace.save()
    return {"rows": rows, "coverage": coverage(workspace, document_tests=test_index)}


def observation_parents(observation: Mapping) -> list[str]:
    """What an observation was raised from: the procedure whose result it
    reports, else the criterion it stands on (a risk with no control, a
    register's answer or a gap verdict)."""

    execution_ref = str(observation.get("execution_ref") or "")
    kind = execution_ref.split(":", 1)[0]
    test_id = str(observation.get("test_id") or "")
    if kind in ("datatest", "doctest") and test_id:
        return [f"{kind}:{test_id}"]
    criterion = str(observation.get("criterion_ref") or "")
    if criterion:
        return [criterion]
    rcm_id = str(observation.get("rcm_id") or "")
    return [f"rcm:{rcm_id}"] if rcm_id else []


def _stamp_observations(workspace: Workspace, before: Mapping[str, str]) -> None:
    """Stamp the observations this roll-up raised or changed."""

    memo: dict[str, str | None] = {}
    for item in workspace.observations:
        if before.get(str(item.get("id"))) == canonical_sha1(material_projection(item)):
            continue
        item["provenance"] = artifact_provenance.computed(
            workspace,
            computation="rollup",
            derived_from=observation_parents(item),
            memo=memo,
        )


def _tally(test_rollups: list[dict]) -> dict:
    """What a criterion's procedures add up to, whatever the criterion is."""
    return {
        "tests": len(test_rollups),
        "completed": sum(item["status"].startswith("completed") for item in test_rollups),
        "passed": sum(item["status"] == "completed_no_exception" for item in test_rollups),
        "failed": sum(item["status"] == "completed_with_exception" for item in test_rollups),
        "blocked": sum(item["status"] == "blocked" for item in test_rollups),
        "review_required": sum(item["status"] == "review_required" for item in test_rollups),
        "draft": sum(item["status"] == "draft" for item in test_rollups),
        "exceptions": sum(item["exception_count"] for item in test_rollups),
        "open_exceptions": sum(item["open_exception_count"] for item in test_rollups),
        "tested_items": sum(item["tested_items"] for item in test_rollups),
        "failed_items": sum(item["failed_items"] for item in test_rollups),
        "incomplete_items": sum(item["incomplete_items"] for item in test_rollups),
        "needs_review_items": sum(item["needs_review_items"] for item in test_rollups),
        "confirmed_items": sum(item["confirmed_items"] for item in test_rollups),
        "assertion_mismatches": sum(item["assertion_mismatches"] for item in test_rollups),
        # What actually fed the conclusion, which is what the reader comparing
        # it against `tests` is asking about. An auditor's conclusion over
        # unsettled evidence counts here because it counts there — a row drawn
        # as "1 of 2" while both fed it would be reporting a gap that no longer
        # exists.
        "conclusion_eligible_tests": sum(
            counts_toward_row_conclusion(item) for item in test_rollups
        ),
        "supplemental_tests": sum(
            item.get("assurance_scope") == "targeted_evidence_only"
            for item in test_rollups
        ),
        "assurance_scopes": sorted(
            {
                str(item["assurance_scope"])
                for item in test_rollups
                if item.get("assurance_scope")
            }
        ),
    }


def unconcluded_rows_preview(
    workspace: Workspace,
    *,
    document_tests: DocumentTestIndex | None = None,
) -> list[str]:
    """:func:`unconcluded_rows` against a freshly derived roll-up, leaving no trace.

    For readers that must know what the *current* evidence concludes but are not
    the roll-up — capability readiness, asked while planning a run that has not
    executed yet. Reading the stored conclusion would answer with what somebody
    last computed, which on a matrix an auditor has concluded on since is a
    question about history.

    The restore is the point. ``rollup`` decides whether to write by hashing
    ``rcm`` and ``observations`` before its own pass and again after, so a
    caller that has already applied the roll-up in memory leaves it comparing a
    mutated state with itself: it finds no change and skips the save, and the
    row on disk keeps a conclusion the evidence has moved past. Readiness runs
    on the same workspace object the executor then rolls up, so a probe that
    left its mutations behind silently cost the run its write — an auditor's
    hand-set conclusion recomputed correctly, reported correctly, and never
    persisted. Those two collections are exactly what that hash covers, so
    putting them back is what makes this a read.
    """
    document_tests = document_tests or document_test_index(workspace)
    before_rcm = copy.deepcopy(workspace.rcm)
    before_observations = copy.deepcopy(workspace.observations)
    try:
        rollup(workspace, persist=False, document_tests=document_tests)
        return unconcluded_rows(workspace, document_tests=document_tests)
    finally:
        # In place: the executor holds these lists, not the attribute.
        workspace.rcm[:] = before_rcm
        workspace.observations[:] = before_observations


def counts_toward_row_conclusion(test_rollup: Mapping[str, object]) -> bool:
    """Whether one test's conclusion feeds the row's.

    Eligibility is a statement about the *evidence*: a test whose execution
    never settled cannot, on its own, establish anything about the control, so
    a conclusion derived from it is not allowed to reach the row.

    An auditor's own conclusion is not derived from it. It is their judgment,
    and it stands whatever the evidence did — the same rule the evidence
    ceiling below already follows, for the same reason: downgrading or
    discarding a conclusion an auditor signed leaves the file asserting
    something nobody decided. Discarding it is the worse half, because the save
    is accepted and then quietly ignored: an auditor concluded two tests on this
    engagement, watched the row stay unconcluded, and had nothing to act on.

    What the file owes in exchange is disclosure, never prevention — see
    `doc_tests.record_conclusion_override`, which states what was still open
    beside the conclusion that was reached over it.

    ``no_conclusion`` is the absence of a decision, so an auditor who selects it
    has not reached one; the test stays out either way.
    """
    if test_rollup.get("conclusion_eligible"):
        return True
    return (
        str(test_rollup.get("control_conclusion_source") or "none") == "auditor"
        and str(test_rollup.get("control_conclusion") or "no_conclusion")
        in CONCLUDED_CONTROL_CONCLUSIONS
    )


def unconcluded_rows(
    workspace: Workspace,
    *,
    document_tests: DocumentTestIndex | None = None,
) -> list[str]:
    """RCM rows that reached no conclusion and stated no reason why not.

    The single definition of "this row still owes a conclusion", read by
    :func:`completion` for the record's disclosure and by the roll-up
    capability's readiness for the scheduler. They asked it differently once:
    readiness asked only whether a row carried an ``execution_rollup`` dict at
    all, which every rolled row does, so it reported satisfied while the record
    reported twenty-two rows outstanding. The run then reused the capability and
    said nothing needed doing, and the record redrew the same Run button — a
    button that could not, on any press, change what the record was asking for.

    A row with no tests at all has made no statement about why it could not
    conclude, and ``all`` over an empty list agrees with anything: twenty rows
    carrying ``no_conclusion`` against zero tests reported nothing outstanding,
    and the engagement record drew the roll-up as filed on a matrix that had
    never been tested. Absence of a test is the opposite of a stated limitation,
    so the tests are required to be non-empty rather than allowed to satisfy the
    rule vacuously.

    Reads the roll-up already on each row. Callers that need it derived from the
    current execution artifacts roll up first — :func:`completion` does, and so
    does the capability readiness — because a stored conclusion is what somebody
    once computed, not what the evidence says now.
    """
    document_tests = document_tests or document_test_index(workspace)
    return [
        row["id"] for row in workspace.rcm
        if (row.get("execution_rollup") or {}).get("control_conclusion") == "no_conclusion"
        and not (
            (row_tests := _tests(workspace, row["id"], document_tests))
            and all(
                str(test["item"].get("scope_limitations") or "").strip()
                for test in row_tests
            )
        )
    ]


def conclusions_await_auditor(
    workspace: Workspace,
    *,
    unconcluded: list[str] | None = None,
    document_tests: DocumentTestIndex | None = None,
) -> list[str]:
    """Unconcluded rows that no roll-up can advance, so a person has to.

    The roll-up changes a row's conclusion by one route only: adopting a Data
    Test's own verdict and deriving the row from it again. Where no test behind
    the unconcluded rows has a verdict left to adopt, running it again computes
    the same answer it computed last time, and the record that keeps offering it
    is asking the auditor to press a button that cannot move.

    Everything left in that state is waiting on a judgment. A document test that
    settled on ``needs_manual_check`` said the record could not answer the
    question; one with no attached document never had evidence to read. Neither
    is a defect the run can repair, and both close the same two ways — an
    auditor concludes the row, or states the scope limitation that says why they
    cannot.

    Empty while any verdict is still unadopted: the run has real work then, and
    the rows it would conclude are not the auditor's to answer yet.

    Derives the roll-up itself rather than reading the one on the rows, so the
    answer does not depend on whether the caller happened to roll up first —
    reading the stored value gave seven rows where a derived one gave three,
    which is the sort of ordering the roll-up has been caught by once already.
    The derivation restores what it touched; see :func:`unconcluded_rows_preview`.

    ``unconcluded`` is for the caller that has already asked. The engagement
    record reads its unconcluded rows from ``completion`` and draws the whole
    ledger from that one answer; deriving a second one here would let the row's
    reason disagree with the row, which is the fault this whole path exists to
    remove. Only the rule — unconcluded, and nothing left to adopt — lives here.
    """
    document_tests = document_tests or document_test_index(workspace)
    if unconcluded is None:
        unconcluded = unconcluded_rows_preview(workspace, document_tests=document_tests)
    # Only rows somebody actually looked at. A row with no linked test has
    # reached no conclusion either, and `unconcluded_rows` counts it — rightly,
    # since an untested control is not a concluded one — but what it is waiting
    # for is the fieldwork, not a judgment. Asking the auditor to conclude a
    # control nobody tested names the wrong debt, and names it on the row that
    # would otherwise say plainly that the tests have not run.
    #
    # A linked test is not a test somebody looked at either. A row whose tests
    # are specified and waiting for the fieldwork run is owed that run, not a
    # judgment: counting it here told the auditor to conclude nine controls on
    # an engagement whose fieldwork had not started.
    tested = []
    for rcm_id in unconcluded:
        row_tests = _tests(workspace, rcm_id, document_tests)
        if row_tests and not any(awaits_execution(test) for test in row_tests):
            tested.append(rcm_id)
    if not tested:
        return []
    if unconcluded_data_tests(
        workspace, rcm_ids=set(tested), document_tests=document_tests
    ):
        return []
    return tested


def unconcluded_data_tests(
    workspace: Workspace,
    *,
    rcm_ids: set[str] | None = None,
    document_tests: DocumentTestIndex | None = None,
) -> list[str]:
    """Data Tests behind these rows that ran and were never concluded.

    A Data Test carries its own deterministic verdict — ``evaluation``'s
    ``suggested_control_conclusion``, computed from the run that produced the
    result — but adopting it is a separate act from running, and only the
    agent's own execution path performs it. A test run from the register
    instead keeps ``control_conclusion_source`` at ``none`` and its verdict goes
    unread, which is correct while an auditor intends to conclude it and a dead
    end once nobody does: the row above it can never conclude, because a row's
    conclusion is derived from its tests' and nothing re-visits a test that
    already holds a durable result.

    Listed here, not concluded here. What to do about them belongs to the
    roll-up executor, which is the only caller that is allowed to write.

    Never a test an auditor has ruled on: ``control_conclusion_source`` of
    ``auditor`` is their judgment, and ``auto_disposition`` stands aside from it
    for the same reason this does.
    """
    document_tests = document_tests or document_test_index(workspace)
    selected = None if rcm_ids is None else set(rcm_ids)
    pending: list[str] = []
    for row in workspace.rcm:
        if selected is not None and row["id"] not in selected:
            continue
        for test in _tests(workspace, row["id"], document_tests):
            if test["kind"] != "datatest":
                continue
            item = test["item"]
            if not data_test_has_durable_result(item):
                continue
            if str(item.get("control_conclusion_source") or "none") == "auditor":
                continue
            if item.get("control_conclusion") in CONCLUDED_CONTROL_CONCLUSIONS:
                continue
            # The verdict has to be one the evaluation actually reached.
            # ``auto_disposition`` declines a run it cannot rule on, and a test
            # listed here that it then declines would be reported as concluded
            # by a caller that only counts what it handed over.
            evaluation = item.get("evaluation") or {}
            if str(evaluation.get("state") or "not_run") in {"not_run", "inconclusive"}:
                continue
            if evaluation.get("suggested_control_conclusion") not in CONCLUDED_CONTROL_CONCLUSIONS:
                continue
            pending.append(test["id"])
    return pending


def completion(
    workspace: Workspace,
    *,
    document_tests: DocumentTestIndex | None = None,
) -> dict:
    # Completion is used by dashboard/report GET paths. It must derive current
    # outcomes without turning a read into an optimistic-concurrency write.
    document_tests = document_tests or document_test_index(workspace)
    rolled = rollup(workspace, persist=False, document_tests=document_tests)
    return completion_from_rollup(workspace, document_tests, rolled)


def completion_from_rollup(
    workspace: Workspace, document_tests: DocumentTestIndex, rolled: dict
) -> dict:
    """Read completion from the workspace and index just updated by this rollup."""
    cov = rolled["coverage"]
    linked = [
        (row, test)
        for row in workspace.rcm
        for test in _tests(workspace, row["id"], document_tests)
    ]
    incomplete_outcomes = [
        {"rcm_id": row["id"], "test_id": test["id"], "status": test["item"].get("status")}
        for row, test in linked
        if test["item"].get("status")
        not in {
            "blocked", "review_required", "completed", "completed_no_exception",
            "completed_with_exception", "not_applicable",
        }
    ]
    blank_conclusions = [
        {"rcm_id": row["id"], "test_id": test["id"]}
        for row, test in linked
        if str(test["item"].get("status") or "").startswith("completed")
        and (
            test["kind"] != "doctest"
            or doc_tests.conclusion_eligible(test["item"])
        )
        and (
            test["item"].get("control_conclusion") not in CONCLUDED_CONTROL_CONCLUSIONS
            # A conclusion reached against evidence that has since moved is a
            # record of what somebody once thought, not a current conclusion.
            or test["item"].get("control_conclusion_stale")
        )
    ]
    blocked_without_plan = [
        {
            "rcm_id": row["id"], "test_id": test["id"],
            "missing": [
                label
                for label, present in (
                    ("scope limitation", bool(str(test["item"].get("scope_limitations") or "").strip())),
                    ("next action", bool(str(test["item"].get("next_action") or "").strip())),
                    ("evidence request", any(
                        request.get("document_test_id") == test["id"]
                        and request.get("status") in {"open", "requested"}
                        for request in workspace.evidence_requests
                    )),
                )
                if not present
            ],
        }
        for row, test in linked
        if test["item"].get("status") == "blocked"
    ]
    blocked_without_plan = [item for item in blocked_without_plan if item["missing"]]
    # A row that reached no conclusion is owed one, unless every test behind it
    # says why it could not be reached — see :func:`unconcluded_rows`, which
    # owns the rule so the roll-up capability's readiness and this payload
    # cannot disagree about which rows are still owed a conclusion.
    rcm_without_conclusion = unconcluded_rows(workspace, document_tests=document_tests)
    # A conclusion that was capped rather than earned. Reported separately from
    # the rows that reached no conclusion at all, because "we tested less than
    # this claims" and "we could not look" are different disclosures. A ceiling
    # noted beside a conclusion the auditor set by hand is neither: the judgment
    # was made deliberately and the limitation stays on the row, so it is not
    # listed here as something still to resolve.
    evidence_ceilings = [
        {
            "rcm_id": row["id"],
            "reason": str((row.get("execution_rollup") or {}).get("evidence_ceiling")),
        }
        for row in workspace.rcm
        if (row.get("execution_rollup") or {}).get("evidence_ceiling")
        and (row.get("execution_rollup") or {}).get("evidence_ceiling_applied", True)
    ]
    pending_cycle_dispositions = [
        {
            "rcm_id": row["id"],
            "test_id": test["id"],
            "item_id": str(item.get("id") or "") or None,
        }
        for row, test in linked
        if test["kind"] == "doctest"
        and doc_tests.is_cycle_test(test["item"])
        for item in (test["item"].get("items") or [{}])
        if not item
        or not doc_tests.item_disposition_current(test["item"], item)
    ]
    technical = bool(cov["invalid_test_parents"] or cov["completed_without_durable_result"])
    open_items = bool(
        cov["issue_count"]
        or incomplete_outcomes
        or blank_conclusions
        or blocked_without_plan
        or rcm_without_conclusion
        or pending_cycle_dispositions
        or any(
            test["item"].get("status") in {"blocked", "review_required"}
            for _row, test in linked
        )
    )
    status = "completed_with_issues" if technical else "completed_with_open_items" if open_items else "completed"
    return {
        "status": status,
        "coverage": cov,
        "incomplete_outcomes": incomplete_outcomes,
        "blank_conclusions": blank_conclusions,
        # An unattended run concludes on its own so the engagement can finish
        # without an auditor, which is what auto mode is for. This says how much
        # of the file that accounts for. Deliberately a disclosure and not a
        # gate: it does not hold completion, it just stops "completed" from
        # implying somebody read it.
        "unreviewed_agent_conclusions": [
            {"rcm_id": row["id"], "test_id": test["id"]}
            for row, test in linked
            if test["item"].get("control_conclusion_source") == "agent"
        ],
        "blocked_without_plan": blocked_without_plan,
        "rcm_without_conclusion": rcm_without_conclusion,
        "evidence_ceilings": evidence_ceilings,
        "pending_cycle_dispositions": pending_cycle_dispositions,
        # What the audit never framed a procedure over, from the data's side
        # rather than the matrix's. Reported alongside the ceilings because it
        # is the same disclosure one level out: a ceiling says a conclusion
        # claims more than its evidence, this says a population holds columns
        # no evidence was gathered about at all. Counts only — this payload is
        # embedded whole into the report's model context, which is not given
        # the shape of the data.
        "untested_columns": column_coverage.untested_column_summary(workspace),
        # The promotion guarantee, restated as something the run can say about
        # itself: a saved procedure that computed exceptions and was neither
        # carried into a test nor recorded as declined is the exact loss the
        # promotion capability exists to close, so a non-empty count here is a
        # regression rather than a scope note.
        "undispositioned_analyses": len(analysis_promotion.candidates(workspace)),
        "declined_analyses": len(analysis_promotion.declined(workspace)),
    }
