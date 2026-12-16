"""Deterministic executors for audit fieldwork capabilities.

None of these performs a model call. ``roll_up_results`` recomputes each RCM
row's derived result and its observations from the current execution artifacts and
commits only material changes; it binds through the scheduler's deterministic
execution path for ``results.rolled_up``. As with the reporting siblings, the
exception observations are created directly during roll-up and feed finding
creation without a separate checkpoint.

``execute_data_test`` is the registered commit for ``fieldwork.executed``
Data Test units: it owns the planned-test parent guard, auditor-edit
preservation, and the authoritative data-dependent validation that the worker's
bundle-only gate cannot perform.

``run_data_test`` and ``run_document_test`` are the deterministic halves of
``fieldwork.executed``: local Polars computation and local document comparison.
Neither calls a model — the one model-backed unit kind of that capability
(document Q&A) has its own registered worker and the ``fieldwork.document_qa``
executor below.
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Mapping
from dataclasses import dataclass

from ... import (
    artifact_provenance,
    cycle_vouching,
    data_tests,
    doc_tests,
    document_population,
    document_schemas,
    rcm_execution,
)
from ...evidence import document_anchor
from ...workspace_transactions import (
    ParentConflict,
    canonical_sha1,
    mutate,
    parent_hashes,
)
from ...workspaces import Workspace, WorkspaceError, sync_workspace
from .. import joins as join_diagnostics
from ..capabilities import _shared as audit_hashes
from .model import (
    EXECUTORS,
    ExecutorConcurrency,
    ExecutorDefinition,
    ExecutorReconciliation,
    ExecutorRequest,
    ExecutorResult,
)

RESULT_REF_PREFIX = "rcm"


def _sha256_text(value: str) -> str:
    return f"sha256:{hashlib.sha256(value.encode('utf-8')).hexdigest()}"


def _plain_json(value: object) -> object:
    """Deep-copy frozen proposal values back to plain JSON containers."""
    if isinstance(value, Mapping):
        return {str(key): _plain_json(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain_json(item) for item in value]
    return value


def data_test_ref(data_test_id: str) -> str:
    """The stable artifact reference for one durable Data Test."""

    return f"datatest:{data_test_id}"


def document_test_ref(document_test_id: str) -> str:
    """The stable artifact reference for one durable Document Test."""

    return f"doctest:{document_test_id}"


def result_ref(rcm_id: str) -> str:
    """The stable artifact reference for one rolled-up RCM row result."""

    return f"{RESULT_REF_PREFIX}:{rcm_id}"


def adopt_pending_conclusions(
    workspace: Workspace, *, rcm_ids: set[str] | None = None
) -> list[str]:
    """Conclude Data Tests that ran and were never concluded; return their ids.

    A Data Test computes its verdict when it runs and adopts it separately, and
    only the agent's own execution path performs the second act. A test run from
    the register keeps ``control_conclusion_source`` at ``none``, and because
    nothing re-visits a test that already holds a durable result, that verdict
    stays unread for good — the row above it derives its conclusion from its
    tests and so can never reach one either. The roll-up is where that becomes
    visible and the only stage that can still act on it, which is why the act
    lives here: the record calls this row "Control conclusions" and asks it to
    roll the results up *into* them.

    ``auto_disposition`` supplies the guarantees, unchanged — the verdict is the
    deterministic one the evaluation already reached, it is stamped ``agent``,
    and it never touches a conclusion an auditor has ruled on. Each one is then
    disclosed as unreviewed through ``completion``'s
    ``unreviewed_agent_conclusions``, so concluding here adds work to what the
    file says nobody has read rather than quietly closing it.

    Document Tests are deliberately not concluded here. Their conclusion is
    combined from per-document worker answers as those settle, and one that has
    settled on ``no_conclusion`` reached that answer honestly; there is no
    separate verdict sitting unadopted to adopt.
    """

    concluded: list[str] = []
    for data_test_id in rcm_execution.unconcluded_data_tests(
        workspace, rcm_ids=rcm_ids
    ):
        item = data_tests.auto_disposition(workspace, data_test_id)
        # `auto_disposition` declines a run it cannot rule on. It should not
        # reach one here — `unconcluded_data_tests` filters those out — but the
        # caller reports what it concluded, so it counts what actually changed
        # rather than what it asked for.
        if item.get("control_conclusion") in rcm_execution.CONCLUDED_CONTROL_CONCLUSIONS:
            concluded.append(data_test_id)
    concluded.extend(
        doc_tests.adopt_pending_agent_conclusions(workspace, rcm_ids=rcm_ids)
    )
    return concluded


def roll_up_results(
    workspace: Workspace, *, rcm_ids: set[str] | None = None
) -> list[str]:
    """Recompute RCM results and observations; return stable per-row refs.

    Deterministic and self-committing: ``rcm_execution.rollup`` recomputes the
    selected RCM rows' derived results and observations from the current execution
    artifacts and persists only material changes. Observation identities are keyed
    on ``execution_ref``, so a repeated roll-up reuses the same observation rows
    rather than creating duplicates — the result and observation identities stay
    stable across runs. No model call is involved; exception observations feed
    finding creation directly.

    Conclusions are adopted first so the roll-up derives from them in the same
    pass. Rolling up and *then* concluding would leave every row one run behind
    its own tests.
    """

    adopt_pending_conclusions(workspace, rcm_ids=rcm_ids)
    result = rcm_execution.rollup(workspace, rcm_ids=rcm_ids)
    # Rows only: a requirement register's items roll up in the same pass and
    # carry no ``rcm_id``.
    return [result_ref(row["rcm_id"]) for row in result["rows"] if row["rcm_id"]]


def untested_populations(workspace: Workspace) -> list[str]:
    """Imported populations no executed data-test step makes a statement about.

    The counterpart to the anchor rule. That rule stops a step claiming to test
    a population it is not anchored on; this reports the populations nothing
    claimed at all — the gap no individual test can be blamed for and which
    therefore never surfaces. On the engagement this comes from, every data
    test was anchored on the invoice population, so ``requisitions`` was
    untested end to end while nineteen of its rows were unreachable from any
    frame in use, one of them the largest approval breach in the workspace.

    Reach is a per-table statement rather than a row count because a frame's
    grain is its left-most base table: a step anchored on a population sees all
    of its rows, and a step anchored elsewhere sees only those its join matched.
    So a population is either fully covered by some step or covered by none.
    """

    reached: set[str] = set()
    for item in workspace.data_tests:
        last_run = item.get("last_run") or {}
        if not last_run or last_run.get("status") == "error":
            continue
        steps = (item.get("spec") or {}).get("steps") or []
        declared = {
            str(step.get("population") or "").strip()
            for step in steps
            if str(step.get("population") or "").strip()
        }
        if declared:
            reached |= declared
            continue
        # A test with no declared population: an analytics or validation
        # engine, an auditor-authored step, or one written before the field
        # existed. Fall back to the grain of the frames it runs against, so
        # reconciliation does not report a population such a test does cover.
        for name in item.get("table_refs") or []:
            reached.add(join_diagnostics.frame_grain(workspace, str(name)))
    return sorted(
        {str(table.get("name") or "") for table in workspace.tables} - reached - {""}
    )


# --------------------------------------------------------------------------- #
# fieldwork.executed deterministic execution (P7F.2)
# --------------------------------------------------------------------------- #
EVIDENCE_UNAVAILABLE = "Evidence is unavailable."
#: The error a unit settles with when its Document Test is waiting on evidence
#: nobody supplied. A stable code rather than the test's own scope-limitation
#: sentence: that sentence differed per test, so eight such tests were eight
#: unrelated "… stopped: No treasury_deal_ticket record states 'x'" alarms on
#: every run card instead of one line saying evidence is outstanding. The
#: reason itself stays where it is read — the test's scope limitation and its
#: evidence requests.
EVIDENCE_AWAITED = "document_test_awaits_evidence"


@dataclass(frozen=True)
class ExecutionOutcome:
    """The durable result of one deterministic execution unit."""

    artifact_ref: str
    status: str
    error: str | None = None
    # False when nothing was executed, so the caller emits no change signal.
    executed: bool = True


def data_test_result_ref(data_test_id: str, result_id: str) -> str:
    """The stable reference for one immutable Data Test result."""

    return f"datatest:{data_test_id}:{result_id}"


def run_data_test(workspace: Workspace, data_test_id: str) -> ExecutionOutcome:
    """Run one durable Data Test locally and classify its result.

    Deterministic and self-committing: ``data_tests.run`` computes the candidate
    with Polars and commits it under the Data Test definition's own parent-hash
    guard, so a definition changed since the run started surfaces as a conflict
    rather than a result attributed to the wrong basis. Only a run that could
    not execute is ``blocked``; a run the semantic checks merely doubt still
    concludes, carrying those doubts on the record as warnings.
    """

    result = data_tests.run(workspace, data_test_id)
    ref = data_test_result_ref(data_test_id, str(result["id"]))
    if result.get("status") == "review_required":
        return ExecutionOutcome(
            ref,
            "blocked",
            result.get("error") or "; ".join(result.get("semantic_issues") or []),
        )
    # An unattended run has to conclude or nothing downstream can proceed, and
    # the evaluation is deterministic enough to support one. It is a separate
    # act from the run, stamped ``agent``, and it stands aside for anything an
    # auditor has already decided. Semantic issues qualify that conclusion —
    # they travel with the result and into the roll-up — rather than withhold it.
    data_tests.auto_disposition(workspace, data_test_id)
    return ExecutionOutcome(ref, "succeeded")


def _register_blocked_unit(workspace: Workspace, test_id: str, unit_id: str) -> None:
    """Point this test's open evidence requests at the unit they block.

    Recording the blocked unit is what lets a later document import unblock the
    exact workflow unit, so it belongs with the durable write rather than with
    the scheduler.
    """

    def outstanding(candidate: Workspace) -> list[dict]:
        return [
            request
            for request in candidate.evidence_requests
            if request.get("document_test_id") == test_id
            and request.get("status") == "open"
            and request.get("blocked_unit_id") != unit_id
        ]

    # Nothing to record must not advance the workspace revision: a blocked unit
    # is re-evaluated on every continuation, and a no-op write would make each
    # one look like a change to anything holding a revision.
    if not outstanding(workspace):
        return

    def commit(fresh: Workspace) -> None:
        for request in outstanding(fresh):
            request["blocked_unit_id"] = unit_id
            request["updated"] = fresh._updated_now()

    committed = mutate(workspace, commit)
    sync_workspace(workspace, committed.workspace)


def run_document_test(
    workspace: Workspace,
    test_id: str,
    *,
    unit_id: str,
    run_id: str,
) -> ExecutionOutcome:
    """Run one durable Document Test's outstanding items locally.

    Every unit kind reaching this function is deterministic: vouching items are
    compared against extracted page text locally, and the remaining kinds are
    marked for manual review. Document Q&A answers are *not* produced here — a
    Q&A test expands into ``document_qa_execution`` units that go through the
    registered worker and the injected gateway, so a Q&A test that is not waiting
    on evidence is a contract violation rather than an unbudgeted provider call.
    """

    reference = document_test_ref(test_id)
    test = doc_tests.load_test(workspace, test_id)
    open_request_ids = {
        str(req.get("id") or "")
        for req in workspace.evidence_requests
        if req.get("status") == "open"
    }
    if doc_tests.evidence_blocked(test, open_request_ids=open_request_ids):
        _register_blocked_unit(workspace, test_id, unit_id)
        return ExecutionOutcome(
            reference,
            "blocked",
            EVIDENCE_AWAITED,
            executed=False,
        )
    if test.get("kind") == "qa":
        raise WorkspaceError(
            f"Document Test '{test_id}' answers questions with the model and must "
            "execute as document Q&A units, not as a local document test."
        )
    if test.get("kind") == "cycle_vouch":
        evaluated = cycle_vouching.evaluate_cycle_test(workspace, test)
        doc_tests.refresh_agent_cycle_conclusion(evaluated)
        if (
            evaluated.get("items") == test.get("items")
            and evaluated.get("status") == test.get("status")
            and evaluated.get("control_conclusion") == test.get("control_conclusion")
            and evaluated.get("control_conclusion_source")
            == test.get("control_conclusion_source")
        ):
            return ExecutionOutcome(reference, "succeeded", executed=False)
        # The deterministic outcome is complete, and an AI suggestion is
        # recorded on the test when all items settled. Auditor item sign-off
        # remains explicit.
        doc_tests.save_test(workspace, evaluated)
        return ExecutionOutcome(reference, "succeeded")
    for item in test.get("items") or []:
        if not doc_tests.item_execution_pending(test, item):
            continue
        doc_tests.run_item(workspace, test_id, item["id"], run_id=run_id)
    test = doc_tests.load_test(workspace, test_id)
    rollup = doc_tests.result_rollup(test)
    # A manual-check outcome remains visible in the result rollup but is not an
    # auditor sign-off gate. Only missing evidence blocks this workflow unit.
    test["status"] = "completed"
    outcome = ExecutionOutcome(reference, "succeeded")
    doc_tests.save_test(workspace, test)
    return outcome


# --------------------------------------------------------------------------- #
# fieldwork.document_qa executor (P7F.3)
# --------------------------------------------------------------------------- #
def _stamp_item(
    workspace: Workspace, test_id: str, item_id: str, request: ExecutorRequest, run_id: str | None
) -> dict:
    """Record on a Document Test item which run unit evaluated it (framework 1c).

    The item was made by the test's generation; answering or vouching it
    revises it, so the block keeps that producer and names this unit as the
    edit, with its worker and proposal.
    """

    test = doc_tests.load_test(workspace, test_id)
    item = next(
        (value for value in test.get("items") or [] if str(value.get("id")) == item_id), None
    )
    if item is None:
        return {}
    item["provenance"] = artifact_provenance.revised_by_run(item, request, run_id=run_id)
    doc_tests.save_test(workspace, test)
    return item


DOCUMENT_QA_EXECUTOR_ID = "fieldwork.document_qa"
def document_qa_answer_ref(
    test_id: str,
    item_id: str,
    document_id: str,
    *,
    record_index: object = None,
) -> str:
    """The stable reference for one assessment unit's Q&A answer."""

    reference = f"doctest:{test_id}:item:{item_id}:document:{document_id}"
    if record_index is None:
        return reference
    return f"{reference}:record:{int(record_index)}"


@dataclass
class DocumentQaExecutorTarget:
    """Mutable target for one assessment unit's Q&A answer commit."""

    workspace: Workspace
    run_id: str
    test_id: str
    item_id: str
    document_id: str
    #: Which record of the document this answer settles. ``None`` for a
    #: document-grained question, whose unit of assessment is the whole file.
    record_index: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.workspace, Workspace):
            raise ValueError("Document Q&A executor target requires a Workspace.")
        for field_name in ("run_id", "test_id", "item_id", "document_id"):
            value = str(getattr(self, field_name) or "").strip()
            if not value:
                raise ValueError(
                    f"Document Q&A executor target requires a {field_name}."
                )
            setattr(self, field_name, value)
        if self.record_index is not None:
            self.record_index = int(self.record_index)


def _validated_document_qa(
    request: ExecutorRequest,
    target: object,
) -> tuple[DocumentQaExecutorTarget, str, str, str, str, list[dict]]:
    if not isinstance(target, DocumentQaExecutorTarget):
        raise WorkspaceError(
            "Document Q&A executor requires a DocumentQaExecutorTarget."
        )
    parent_ref = document_test_ref(target.test_id)
    if set(request.expected_parents) != {parent_ref}:
        raise WorkspaceError(
            "Document Q&A executor requires exactly its Document Test parent hash."
        )
    answer = request.proposal.get("answer")
    if not isinstance(answer, str):
        raise WorkspaceError("The accepted document Q&A proposal has no answer.")
    conclusion = request.proposal.get("conclusion")
    if conclusion is not None and not isinstance(conclusion, str):
        raise WorkspaceError("The accepted document Q&A proposal has no conclusion.")
    control_conclusion = str(
        request.proposal.get("control_conclusion")
        or {"accepted": "effective", "exception": "ineffective"}.get(
            request.proposal.get("outcome"), "no_conclusion"
        )
    )
    if control_conclusion not in doc_tests.CONTROL_CONCLUSIONS:
        raise WorkspaceError(
            "The accepted document Q&A proposal has no valid control conclusion."
        )
    outcome = str(request.proposal.get("outcome") or "")
    if outcome not in {"accepted", "exception", "needs_manual_check"}:
        raise WorkspaceError("The accepted document Q&A proposal has no valid outcome.")
    citations = [
        (
            {"field": str(citation["field"])}
            if citation.get("field")
            else {
                "page": int(citation["page"]),
                "excerpt": str(citation.get("excerpt") or ""),
            }
        )
        for citation in _plain_json(request.proposal.get("citations") or [])
        if isinstance(citation, Mapping)
        and (citation.get("field") or citation.get("page") is not None)
    ]
    return target, answer, str(conclusion or answer), control_conclusion, outcome, citations


def _document_qa_result(
    request: ExecutorRequest,
    workspace: Workspace,
    *,
    revision_before: int,
    target: DocumentQaExecutorTarget,
    item: Mapping[str, object],
) -> ExecutorResult:
    refs = [document_test_ref(target.test_id)]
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
            "status": "answered",
            "id": target.test_id,
            "item_id": target.item_id,
            "document_id": target.document_id,
            "answer_ref": document_qa_answer_ref(
                target.test_id,
                target.item_id,
                target.document_id,
                record_index=target.record_index,
            ),
            "record_index": target.record_index,
            "state": str(item.get("state") or ""),
            "action": "answered",
        },
    )


def _field_citation_id(
    workspace: Workspace,
    target: DocumentQaExecutorTarget,
    field_name: str,
) -> str:
    """The citation id the reading recorded for one field of this record."""

    test = doc_tests.load_test(workspace, target.test_id)
    item = next(
        (
            value
            for value in test.get("items") or []
            if str(value.get("id")) == target.item_id
        ),
        {},
    )
    population = item.get("population") or {}
    projection = document_population.record_projection(
        workspace,
        target.document_id,
        int(target.record_index or 0),
        fields=[str(value) for value in population.get("fields") or []],
        identifiers=document_population.identifier_fields(
            document_schemas.load_schema(
                workspace, str(population.get("document_type") or "")
            )
        ),
    )
    entries = (projection.get("fields") or {}).get(field_name) or []
    return str((entries[0] if entries else {}).get("citation") or "")


def execute_document_qa(request: ExecutorRequest, raw_target: object) -> ExecutorResult:
    """Commit one cited Q&A answer under its Document Test parent guard.

    The evidence anchors are built here, from the document as it exists at commit
    time, rather than taken from the proposal: the worker only decides which
    supplied page and excerpt support the answer, so a proposal cannot introduce a
    citation to a document or hash it never saw. The commit is a merge in stable
    document order, so answering one attached document never discards another's.
    """
    target, answer, conclusion, control_conclusion, outcome, citations = _validated_document_qa(
        request, raw_target
    )
    state: dict[str, int] = {}

    def commit(fresh: Workspace) -> dict:
        state["revision_before"] = fresh.revision
        document = next(
            (
                item
                for item in fresh.documents
                if str(item.get("id")) == target.document_id
            ),
            None,
        )
        if document is None:
            raise WorkspaceError(f"Document '{target.document_id}' not found.")
        anchors = []
        for citation in citations:
            resolved = citation
            if citation.get("field"):
                # A field citation names something the *reading* said, and the
                # reading recorded which page and excerpt it read it from. That
                # is what turns it into an anchor, so an answer grounded in a
                # field is grounded in a page the model was never shown.
                resolved = document_population.citation_anchor(
                    fresh,
                    target.document_id,
                    _field_citation_id(
                        fresh, target, str(citation["field"])
                    ),
                )
                if resolved is None:
                    continue
            anchors.append(
                document_anchor(
                    document,
                    int(resolved["page"]),
                    str(resolved["excerpt"]),
                    generated_by=target.run_id,
                )
            )
        doc_tests.commit_llm_assessment(
            fresh,
            target.test_id,
            target.item_id,
            target.document_id,
            {
                "answer": answer,
                "conclusion": conclusion,
                "control_conclusion": control_conclusion,
                "outcome": outcome,
                "citations": anchors,
            },
            record_index=target.record_index,
        )
        return _stamp_item(fresh, target.test_id, target.item_id, request, target.run_id)

    committed = mutate(
        target.workspace,
        commit,
        expected_parents=request.expected_parents,
    )
    target.workspace = committed.workspace
    return _document_qa_result(
        request,
        committed.workspace,
        revision_before=state["revision_before"],
        target=target,
        item=committed.value,
    )


def reconcile_document_qa(
    request: ExecutorRequest,
    raw_target: object,
) -> ExecutorReconciliation:
    """Classify an interrupted Q&A commit without mutating state.

    Committing an answer rewrites the guarded Document Test summary (its ``sha1``
    and ``status``), so an unchanged parent proves the commit never landed. A
    changed parent is reconcilable only when this exact answer is already the
    durable one for that item and document; anything else is a real conflict.
    """
    target, answer, conclusion, control_conclusion, outcome, _citations = _validated_document_qa(
        request, raw_target
    )
    parent_ref = document_test_ref(target.test_id)
    current = Workspace(target.workspace.root)
    current_parent = parent_hashes(current, [parent_ref])[parent_ref]
    expected_parent = request.expected_parents[parent_ref]
    if current_parent == expected_parent:
        return ExecutorReconciliation("not_applied")
    if current.revision <= request.expected_revision:
        return ExecutorReconciliation(
            "conflict",
            reason=str(
                ParentConflict(
                    parent_ref, expected_parent, current_parent, current.revision
                )
            ),
        )
    test = doc_tests.load_test(current, target.test_id)
    item = next(
        (
            value
            for value in test.get("items") or []
            if str(value.get("id")) == target.item_id
        ),
        None,
    )
    durable = (
        (item or {}).get("llm_answers") or (item or {}).get("qa_answers") or {}
    ).get(
        document_population.unit_key(target.document_id, target.record_index)
    ) or {}
    if str(durable.get("answer") or "") != answer:
        return ExecutorReconciliation(
            "conflict",
            reason=(
                "The Document Test changed before the interrupted Q&A commit was "
                "reconciled."
            ),
        )
    if str(durable.get("conclusion") or durable.get("answer") or "") != conclusion:
        return ExecutorReconciliation(
            "conflict",
            reason=(
                "The Document Test conclusion changed before the interrupted Q&A "
                "commit was reconciled."
            ),
        )
    if str(durable.get("control_conclusion") or "no_conclusion") != control_conclusion:
        return ExecutorReconciliation(
            "conflict",
            reason=(
                "The Document Test control conclusion changed before the interrupted "
                "Q&A commit was reconciled."
            ),
        )
    if str(durable.get("outcome") or "") != outcome:
        return ExecutorReconciliation(
            "conflict",
            reason=(
                "The Document Test outcome changed before the interrupted Q&A "
                "commit was reconciled."
            ),
        )
    target.workspace = current
    return ExecutorReconciliation(
        "already_applied",
        result=_document_qa_result(
            request,
            current,
            revision_before=max(request.expected_revision, current.revision - 1),
            target=target,
            item=item or {},
        ),
        reason="The accepted document Q&A answer already holds.",
    )


DOCUMENT_QA_EXECUTOR = ExecutorDefinition(
    executor_id=DOCUMENT_QA_EXECUTOR_ID,
    concurrency=ExecutorConcurrency("parent_hashes"),
    implementation=execute_document_qa,
    reconciler=reconcile_document_qa,
)

EXECUTORS.register(DOCUMENT_QA_EXECUTOR)


__all__ = [
    "DOCUMENT_QA_EXECUTOR",
    "DOCUMENT_QA_EXECUTOR_ID",
    "DocumentQaExecutorTarget",
    "EVIDENCE_AWAITED",
    "EVIDENCE_UNAVAILABLE",
    "ExecutionOutcome",
    "data_test_result_ref",
    "document_qa_answer_ref",
    "execute_document_qa",
    "reconcile_document_qa",
    "run_data_test",
    "run_document_test",
    "document_test_ref",
    "RESULT_REF_PREFIX",
    "data_test_ref",
    "result_ref",
    "roll_up_results",
    "adopt_pending_conclusions",
]


# --------------------------------------------------------------------------- #
# fieldwork.cycle_vouch executor
# --------------------------------------------------------------------------- #
CYCLE_VOUCH_EXECUTOR_ID = "fieldwork.cycle_vouch"


def cycle_vouch_item_ref(test_id: str, item_id: str) -> str:
    """The stable reference for one judged cycle item."""

    return f"doctest:{test_id}:cycleitem:{item_id}"


@dataclass
class CycleVouchExecutorTarget:
    """Mutable target for one judged cycle item commit."""

    workspace: Workspace
    run_id: str
    test_id: str
    item_id: str

    def __post_init__(self) -> None:
        if not isinstance(self.workspace, Workspace):
            raise ValueError("Cycle vouch executor target requires a Workspace.")
        for field_name in ("run_id", "test_id", "item_id"):
            value = str(getattr(self, field_name) or "").strip()
            if not value:
                raise ValueError(
                    f"Cycle vouch executor target requires a {field_name}."
                )
            setattr(self, field_name, value)


def _validated_cycle_vouch(
    request: ExecutorRequest, target: object
) -> tuple[CycleVouchExecutorTarget, dict[str, dict]]:
    if not isinstance(target, CycleVouchExecutorTarget):
        raise WorkspaceError(
            "Cycle vouch executor requires a CycleVouchExecutorTarget."
        )
    parent_ref = document_test_ref(target.test_id)
    if set(request.expected_parents) != {parent_ref}:
        raise WorkspaceError(
            "Cycle vouch executor requires exactly its Document Test parent hash."
        )
    judgments: dict[str, dict] = {}
    for cell in _plain_json(request.proposal.get("cells") or []):
        if not isinstance(cell, Mapping):
            continue
        verdict = cycle_vouching.JUDGED_VERDICTS.get(str(cell.get("verdict") or ""))
        if verdict is None:
            raise WorkspaceError(
                "The accepted cycle vouch proposal carries an unknown verdict."
            )
        judgments[str(cell.get("check_id") or "")] = {
            "verdict": verdict,
            "reason": str(cell.get("reason") or ""),
        }
    if not judgments:
        raise WorkspaceError("The accepted cycle vouch proposal judged nothing.")
    return target, judgments


def execute_cycle_vouch(request: ExecutorRequest, raw_target: object) -> ExecutorResult:
    """Commit one item's judged verdicts under its Document Test parent guard.

    The verdicts are merged by re-evaluating the test with this item's judgments
    supplied, so every stored result is rebuilt from the evidence as it stands at
    commit time and carries the input hashes that decide staleness. A judgment
    naming an assertion the item no longer holds simply never lands: the merge is
    driven by the assertions, not by the proposal.
    """
    target, judgments = _validated_cycle_vouch(request, raw_target)
    state: dict[str, int] = {}

    def commit(fresh: Workspace) -> dict:
        state["revision_before"] = fresh.revision
        test = doc_tests.load_test(fresh, target.test_id)
        evaluated = cycle_vouching.evaluate_cycle_test(
            fresh, test, judgments={target.item_id: judgments}
        )
        doc_tests.refresh_agent_cycle_conclusion(evaluated)
        doc_tests.save_test(fresh, evaluated)
        stamped = _stamp_item(fresh, target.test_id, target.item_id, request, target.run_id)
        return stamped or next(
            (
                item
                for item in evaluated.get("items") or []
                if str(item.get("id")) == target.item_id
            ),
            {},
        )

    committed = mutate(
        target.workspace, commit, expected_parents=request.expected_parents
    )
    target.workspace = committed.workspace
    refs = [document_test_ref(target.test_id)]
    item = committed.value or {}
    return ExecutorResult(
        executor_id=request.executor_id,
        capability_id=request.capability_id,
        unit_id=request.unit_id,
        workspace_revision_before=state["revision_before"],
        workspace_revision_after=committed.workspace.revision,
        artifact_refs=refs,
        applied_parents=dict(request.expected_parents),
        postcondition_hashes=parent_hashes(committed.workspace, refs),
        output={
            "status": "judged",
            "id": target.test_id,
            "item_id": target.item_id,
            "item_ref": cycle_vouch_item_ref(target.test_id, target.item_id),
            "state": str((item.get("evaluation") or {}).get("state") or ""),
            "action": "judged",
        },
    )


def reconcile_cycle_vouch(
    request: ExecutorRequest, raw_target: object
) -> ExecutorReconciliation:
    """Classify an interrupted judgment commit without mutating state.

    An unchanged parent proves the commit never landed. A changed parent is
    reconcilable only when this item already carries a current evaluation with
    nothing left awaiting a verdict; anything else is a real conflict.
    """
    target, _judgments = _validated_cycle_vouch(request, raw_target)
    parent_ref = document_test_ref(target.test_id)
    current = Workspace(target.workspace.root)
    if parent_hashes(current, [parent_ref])[parent_ref] == request.expected_parents[parent_ref]:
        # The guarded parent is untouched, so the commit never landed and the
        # unit is free to run again.
        return ExecutorReconciliation("not_applied")
    test = doc_tests.load_test(current, target.test_id)
    item = next(
        (
            value
            for value in test.get("items") or []
            if str(value.get("id")) == target.item_id
        ),
        None,
    )
    if item is None or cycle_vouching.execution_pending(item, cycle=True):
        return ExecutorReconciliation(
            "conflict", reason="The cycle item is still awaiting a verdict."
        )
    return ExecutorReconciliation(
        "already_applied",
        result=ExecutorResult(
            executor_id=request.executor_id,
            capability_id=request.capability_id,
            unit_id=request.unit_id,
            workspace_revision_before=current.revision,
            workspace_revision_after=current.revision,
            artifact_refs=[parent_ref],
            applied_parents=dict(request.expected_parents),
            postcondition_hashes=parent_hashes(current, [parent_ref]),
            output={
                "status": "judged",
                "id": target.test_id,
                "item_id": target.item_id,
                "item_ref": cycle_vouch_item_ref(target.test_id, target.item_id),
                "state": str((item.get("evaluation") or {}).get("state") or ""),
                "action": "judged",
            },
        ),
        reason="The accepted cycle judgment already holds.",
    )


CYCLE_VOUCH_EXECUTOR = ExecutorDefinition(
    executor_id=CYCLE_VOUCH_EXECUTOR_ID,
    concurrency=ExecutorConcurrency("parent_hashes"),
    implementation=execute_cycle_vouch,
    reconciler=reconcile_cycle_vouch,
)

EXECUTORS.register(CYCLE_VOUCH_EXECUTOR)

__all__ += [
    "CYCLE_VOUCH_EXECUTOR",
    "CYCLE_VOUCH_EXECUTOR_ID",
    "CycleVouchExecutorTarget",
    "cycle_vouch_item_ref",
    "execute_cycle_vouch",
    "reconcile_cycle_vouch",
]
