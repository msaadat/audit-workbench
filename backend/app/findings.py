"""First-class audit findings with provenance and durable evidence links.

A finding is a typed spine — severity, provenance, and the criteria/test/
execution/evidence references that make it traceable — carrying one free-Markdown
``narrative``. The narrative's shape is not defined here: it is defined by the
workspace's ``finding`` template, whose ``##`` headings are the sections an
auditor must complete before the finding can be confirmed for formal reporting.
A firm that renames "Root Cause" or drops a section edits that template; no code
here changes. The narrative is written as final report prose and is copied into
the report unchanged.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Mapping

from . import (
    artifact_provenance, control_gaps, criteria, cycle_vouching, doc_tests,
    requirement_registers, templates_store,
)
from .agent import store as agent_store
from .evidence import normalize_anchor, normalize_many
from .workspace_transactions import material_projection, rcm_material_projection
from .workspaces import Workspace, WorkspaceError, _editor_id, slugify

SEVERITIES = ("critical", "high", "medium", "low", "info")
SOURCES = ("agent", "manual", "promoted")

# The narrative fields a finding carried before the template owned its shape.
# Rejected on write so a stale caller fails loudly instead of having its prose
# silently dropped; ``Workspace`` migrates stored records on load.
LEGACY_NARRATIVE_FIELDS = (
    "condition", "criteria", "cause", "effect", "recommendation",
    "severity_rationale",
)
# The one section the product lets an auditor formally defer. ``cause_pending``
# records that the evidence does not yet establish why the exception occurred,
# which is a better answer than an asserted cause fieldwork cannot support. The
# report needs the same set, so that a deferred section reads as a deliberate
# answer rather than rendering as a blank heading.
CAUSE_SECTION_KEYS = frozenset({"cause", "root cause"})


def _now(workspace: Workspace) -> str:
    return workspace._updated_now()


def _record(workspace: Workspace, finding_id: str) -> dict:
    item = next((row for row in workspace.findings if row.get("id") == finding_id), None)
    if item is None:
        raise WorkspaceError(f"Finding '{finding_id}' not found.")
    return item


def _canonical_sha1(value: object) -> str:
    return hashlib.sha1(
        json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest()


def artifact(workspace: Workspace, source_kind: str, source_id: str) -> dict | None:
    """Resolve an evidence source to its current record and material hash.

    The hash covers the *evidentiary basis* of the source — what was tested,
    against what, and what was found. Run stamps, presentation, derived
    roll-ups, and the auditor's own annotations are excluded, so re-running a
    test or recording a conclusion does not read as "the evidence changed".

    This mirrors the discipline ``workspace_transactions.material_projection``
    already applies to parent-conflict hashes; hashing whole records here made
    every finding in a workspace go stale after one unchanged re-run.
    """
    if source_kind == "document":
        # Documents are content-addressed, so their own sha1 is already the
        # material hash: it changes exactly when the bytes change.
        item = next((row for row in workspace.documents if row.get("id") == source_id), None)
        return {"item": item, "sha1": item.get("sha1")} if item else None
    if source_kind == "analysis":
        item = next((row for row in workspace.analyses if row.get("id") == source_id), None)
    elif source_kind == "ruleset":
        item = next((row for row in workspace.rulesets if row.get("id") == source_id), None)
    elif source_kind == "procedure":
        item = next((row for row in workspace.work_program if row.get("id") == source_id), None)
    elif source_kind == "rcm":
        item = next((row for row in workspace.rcm if row.get("id") == source_id), None)
        return (
            {"item": item, "sha1": _canonical_sha1(rcm_material_projection(item))}
            if item
            else None
        )
    elif source_kind == "datatest":
        from . import data_tests

        return data_tests.result_artifact(workspace, source_id)
    elif source_kind == "doctest":
        if not doc_tests.exists(workspace, source_id):
            return None
        item = doc_tests.load_test(workspace, source_id)
        return {"item": item, "sha1": doc_tests.test_evidence_sha1(item)}
    elif source_kind == "answer":
        # A requirement's answer: hashed over what it states, so answering
        # another requirement, or re-saving this one unchanged, is not a change.
        resolved = requirement_registers.resolve_answer(workspace, source_id)
        if resolved is None or resolved[3] is None:
            return None
        record, requirement, column, cell = resolved
        item = requirement_registers.answer_material(record, requirement, column, cell)
        return {"item": item, "sha1": _canonical_sha1(item)}
    elif source_kind == control_gaps.KIND:
        # A risk the matrix shows no control for: hashed over the risk and
        # what a control would have to do, so testing the row or signing it
        # off is not a change, and naming a control removes the source.
        item = next((row for row in workspace.rcm if row.get("id") == source_id), None)
        if item is None or not control_gaps.no_control(item):
            return None
        gap = control_gaps.material(item)
        return {"item": gap, "sha1": _canonical_sha1(gap)}
    elif source_kind == "table":
        item = next((row for row in workspace.tables if row.get("name") == source_id), None)
        if item is None:
            item = next((row for row in workspace.joins if row.get("name") == source_id), None)
        if item is None:
            return None
        return {"item": item, "sha1": _canonical_sha1(workspace._table_signature(source_id))}
    else:
        return None
    return (
        {"item": item, "sha1": _canonical_sha1(material_projection(item))}
        if item
        else None
    )


def validate_evidence(
    workspace: Workspace,
    values: object,
    *,
    require_hash: bool = True,
    allow_changed: bool = False,
) -> list[dict]:
    anchors = normalize_many(values, require_hash=require_hash)
    for anchor in anchors:
        resolved = artifact(workspace, anchor["source_kind"], anchor["source_id"])
        if resolved is None:
            raise WorkspaceError(
                f"Evidence source '{anchor['source_kind']}:{anchor['source_id']}' does not exist."
            )
        if (
            not allow_changed
            and anchor.get("source_sha1")
            and resolved["sha1"] != anchor["source_sha1"]
        ):
            raise WorkspaceError(
                f"Evidence source '{anchor['source_kind']}:{anchor['source_id']}' has changed."
            )
    return anchors


def evidence_warnings(workspace: Workspace, item: dict) -> list[str]:
    """Return stale-evidence warnings without changing a finding's provenance."""
    warnings = []
    for anchor in normalize_many(item.get("evidence_refs"), require_hash=False):
        resolved = artifact(workspace, anchor["source_kind"], anchor["source_id"])
        if resolved is None:
            warnings.append(
                f"Evidence source '{anchor['source_kind']}:{anchor['source_id']}' no longer exists."
            )
        elif anchor.get("source_sha1") and resolved["sha1"] != anchor["source_sha1"]:
            warnings.append(
                f"Evidence source '{anchor['source_kind']}:{anchor['source_id']}' has changed since this finding was drafted."
            )
    # A reference to a criterion that has since been removed — typically an RCM
    # row, because the matrix was regenerated under new ids — is kept on the
    # finding and named here, rather than being silently dropped. The semantic
    # refs beside it are what still place the finding under its process.
    cited = criteria.finding_refs(item)
    if cited:
        known = criteria.known_refs(workspace)
        for ref in cited:
            if ref not in known:
                warnings.append(f"{criteria.label(ref)} no longer exists.")
    test_refs = [str(value) for value in item.get("test_refs") or []]
    if test_refs:
        known_tests = _known_test_ids(workspace)
        for ref in test_refs:
            if ref not in known_tests:
                warnings.append(f"Test '{ref}' no longer exists.")
    return list(dict.fromkeys(warnings))


def rcm_semantic_refs(
    workspace: Workspace,
    rcm_refs: object,
    previous: object = None,
) -> list[str]:
    """The ``semantic_id`` of every row a finding references, plus any it kept.

    RCM rows carry ``semantic_id = rcm:<process>:<risk>``, and a regenerated
    row keeps it while taking a new id. So a finding records both: the id it
    was drafted against and the semantic identity that survives a redraft. A
    previously stored semantic ref is retained even when its row id no longer
    resolves — that is exactly the case it exists for.
    """
    by_id = {
        str(row.get("id")): str(row.get("semantic_id") or "") for row in workspace.rcm
    }
    values = [
        by_id[str(ref)]
        for ref in (rcm_refs or [])
        if by_id.get(str(ref))
    ]
    values.extend(str(value) for value in (previous or []) if str(value or "").strip())
    return list(dict.fromkeys(values))


def _known_test_ids(workspace: Workspace) -> set[str]:
    return {str(item.get("id")) for item in workspace.data_tests} | doc_tests.test_ids(workspace)


def _test_criterion(workspace: Workspace, test_id: str) -> str | None:
    """The criterion one test is linked to, or None when it is unlinked."""
    record = next(
        (item for item in workspace.data_tests if str(item.get("id")) == str(test_id)),
        None,
    )
    if record is None and doc_tests.exists(workspace, str(test_id)):
        record = doc_tests.load_stored_test(workspace, str(test_id))
    return criteria.test_criterion(record) or None if record else None


def covered_test_refs(workspace: Workspace, observation_id: str) -> list[str]:
    """The tests a finding on this observation also stands for.

    A duplicate test on the same row flags exactly the records the lead test
    flags, so the roll-up marks its observation ``covered_by`` the lead's and
    finding expansion skips it -- one exception, one write-up. Nothing on the
    lead's finding recorded that, which left a reader of the record unable to
    see that the duplicate's exception had been answered at all.

    Kept beside ``test_refs`` rather than inside it because the two claim
    different things. ``test_refs`` is support: :func:`_reference_issues`
    validates every entry against the finding's execution results, and this
    finding never read the duplicate's result. It stands for the duplicate's
    exception without resting on its evidence.

    Written at draft time and not maintained afterwards, for the reason
    ``rcm_execution`` gives for keeping finding counts off the RCM row: the
    duplicate grouping is recomputed by a roll-up that does not rewrite
    findings, so this can age. Readers that must be current -- the test tabs'
    "no finding written" count among them -- derive coverage from
    ``observations[].covered_by`` instead, which is the live fact.
    """
    return sorted(
        {
            test_id
            for item in workspace.observations
            if str(item.get("covered_by") or "") == str(observation_id)
            and (test_id := str(item.get("test_id") or ""))
        }
    )


def _validate_links(
    workspace: Workspace,
    criteria_refs: object,
    procedure_refs: object,
    test_refs: object = None,
    *,
    existing: dict | None = None,
) -> tuple[list[str], list[str], list[str]]:
    """Validate a finding's links, tolerating refs it already carries.

    A new reference must resolve. A reference the finding already holds is
    kept even when its target has gone: a row regenerated under a new id or a
    retired test does not unsay what the finding found, and refusing every
    later save of that finding — the UI writes all its refs on each save —
    would lock the auditor out of a record that only needs its warning read.
    """
    cited = criteria.normalize_many(criteria_refs)
    procedures = [str(value) for value in (procedure_refs or [])]
    tests = [str(value) for value in (test_refs or [])]
    held = set(criteria.finding_refs(existing or {}))
    held_tests = {str(value) for value in (existing or {}).get("test_refs") or []}
    known = (criteria.known_refs(workspace) if set(cited) - held else set()) | held
    known_procedures = {row.get("id") for row in workspace.work_program}
    known_tests = (
        _known_test_ids(workspace) if set(tests) - held_tests else set()
    ) | held_tests
    missing_criterion = next((value for value in cited if value not in known), None)
    missing_procedure = next((value for value in procedures if value not in known_procedures), None)
    missing_test = next((value for value in tests if value not in known_tests), None)
    if missing_criterion:
        raise WorkspaceError(f"{criteria.label(missing_criterion)} does not exist.")
    if missing_procedure:
        raise WorkspaceError(f"Procedure reference '{missing_procedure}' does not exist.")
    if missing_test:
        raise WorkspaceError(f"Test reference '{missing_test}' does not exist.")
    return (
        cited,
        list(dict.fromkeys(procedures)),
        list(dict.fromkeys(tests)),
    )


def _changed_criteria(item: dict, changes: dict) -> list[str]:
    """The criteria a finding cites once ``changes`` apply.

    ``criteria_refs`` given is the whole list. ``rcm_refs`` alone — what the
    frontend still sends — replaces the RCM rows and keeps any other kind's
    reference the finding already carries.
    """
    if "criteria_refs" in changes and "rcm_refs" not in changes:
        return criteria.normalize_many(changes["criteria_refs"])
    return criteria.finding_refs({**item, **changes})


def _severity(value: object) -> str:
    result = str(value or "medium").lower()
    if result not in SEVERITIES:
        raise WorkspaceError(f"Finding severity must be one of: {', '.join(SEVERITIES)}.")
    return result


def template_sections(workspace: Workspace) -> list[str]:
    """The section headings the workspace's finding template requires."""
    return templates_store.sections(
        templates_store.get_template(workspace, "finding")["markdown"]
    )


def narrative_scaffold(workspace: Workspace, *, first_section: str = "") -> str:
    """An empty narrative carrying the template's headings.

    A new finding starts from the firm's own structure rather than from a blank
    box, so the auditor edits report prose instead of inventing a shape. The
    scaffold never satisfies the completeness gate: its sections are empty.
    """
    markdown = templates_store.scaffold(
        templates_store.get_template(workspace, "finding")["markdown"]
    )
    body = str(first_section or "").strip()
    if not body:
        return markdown
    headings = templates_store.sections(markdown)
    if not headings:
        return body + "\n"
    return markdown.replace(f"## {headings[0]}", f"## {headings[0]}\n\n{body}", 1)


def narrative_issues(workspace: Workspace, item: dict) -> list[str]:
    """Sections of the finding template this narrative has not answered."""
    narrative = str(item.get("narrative") or "")
    headings = template_sections(workspace)
    if not headings:
        # A template with no sections declares no shape; the gate falls back to
        # requiring that the finding says something at all.
        return [] if templates_store.strip_guidance(narrative).strip() else [
            "the finding narrative is empty"
        ]
    bodies = templates_store.section_bodies(narrative)
    missing = [
        heading
        for heading in headings
        if not bodies.get(templates_store.section_key(heading))
        and not (
            templates_store.section_key(heading) in CAUSE_SECTION_KEYS
            and item.get("cause_pending")
        )
    ]
    return ["narrative section not completed: " + heading for heading in missing]


def _reference_issues(
    workspace: Workspace,
    criteria_refs: set[str],
    test_refs: set[str],
    execution_refs: object,
) -> list[str]:
    """Blockers readable from a finding's links alone, before any narrative.

    Split out of :func:`support_issues` so that
    :func:`observation_support_issues` can ask the same questions of the links
    an observation *would* produce, and the two cannot answer them differently.
    The caller supplies the references because they come from different places:
    a draft carries its own, an observation implies the ones the executor will
    derive from it.
    """
    issues: list[str] = []
    # Resolved once, not once per reference: `_known_test_ids` lists and
    # hydrates every Document Test, which for a cycle-vouching test re-validates
    # every evidence record against every assertion. A finding carrying three
    # test refs paid for that three times over, and callers that walk every
    # finding paid for it again per finding. Left unresolved when there are no
    # refs to check, so a draft without test links still costs nothing.
    known_tests = _known_test_ids(workspace) if test_refs else set()
    for test_id in test_refs:
        if test_id not in known_tests:
            issues.append(f"missing test {test_id}")
            continue
        linked = _test_criterion(workspace, test_id)
        if linked not in criteria_refs:
            issues.append(f"test {test_id} is not covered by the finding's criteria links")
    for value in execution_refs or []:
        kind, separator, source_id = str(value).partition(":")
        if not separator or kind not in {
            "datatest", "doctest", requirement_registers.ANSWER_KIND, control_gaps.KIND,
        }:
            issues.append(f"invalid execution reference {value}")
            continue
        if kind == control_gaps.KIND:
            # The row is its own result: it must still show no control, and
            # be among the finding's criteria.
            row = next((row for row in workspace.rcm if row.get("id") == source_id), None)
            if row is None or not control_gaps.no_control(row):
                issues.append(f"{value} no longer shows a risk with no control")
            elif criteria.ref("rcm", source_id) not in criteria_refs:
                issues.append(f"{value} is not covered by the finding's criteria links")
            continue
        if kind == requirement_registers.ANSWER_KIND:
            # An answer is its own procedure's result: the requirement it
            # answers must be among the finding's criteria, as a test must be.
            resolved = requirement_registers.resolve_answer(workspace, source_id)
            if resolved is None or resolved[3] is None:
                issues.append(f"missing answer {value}")
                continue
            register_id, item_id, _column = requirement_registers.split_answer_id(source_id)
            requirement = criteria.ref(
                requirement_registers.CRITERIA_KIND, f"{register_id}/{item_id}"
            )
            if requirement not in criteria_refs:
                issues.append(f"answer {value} is not covered by the finding's criteria links")
            continue
        if kind == "datatest":
            from . import data_tests

            data_test_id, run_sep, run_id = source_id.partition(":")
            execution = next(
                (test for test in workspace.data_tests if test.get("id") == data_test_id), None
            )
            if execution is None or str(execution.get("id")) not in test_refs:
                issues.append(f"unlinked Data Test result {value}")
                continue
            if run_sep:
                try:
                    data_tests.load_result(workspace, data_test_id, run_id)
                except WorkspaceError:
                    issues.append(f"missing immutable Data Test result {value}")
            elif not execution.get("last_run"):
                issues.append(f"Data Test {data_test_id} has no durable result")
        else:
            if not doc_tests.exists(workspace, source_id):
                issues.append(f"missing Document Test {source_id}")
                continue
            execution = doc_tests.load_stored_test(workspace, source_id)
            if str(execution.get("id")) not in test_refs:
                issues.append(f"unlinked Document Test {source_id}")
            if not str(execution.get("status") or "").startswith("completed"):
                issues.append(f"Document Test {source_id} is not complete")
    return issues


#: Results that are their own procedure's: a requirement's answer, and a
#: matrix row showing a risk with no control.
_RESULTS_WITHOUT_TEST = frozenset({requirement_registers.ANSWER_KIND, control_gaps.KIND})


def answered_only(execution_refs: object) -> bool:
    """Whether every execution a finding cites needs no test behind it.

    A requirement's answer is one: the person who answered the requirement
    performed the procedure, and the answer is its result. A risk the matrix
    shows no control for is another: the planning basis was read for a
    control, and the row records that none was found.
    """

    values = [str(value) for value in execution_refs or () if str(value)]
    return bool(values) and all(
        value.partition(":")[0] in _RESULTS_WITHOUT_TEST for value in values
    )


def current_control_gap(workspace: Workspace, observation: Mapping) -> bool:
    """Whether the row an observation was raised from still shows the risk
    with no control, unchanged since."""

    stored = observation.get("control_gap") if isinstance(observation.get("control_gap"), Mapping) else {}
    row_id = control_gaps.row_id_of(observation.get("execution_ref"))
    row = next((row for row in workspace.rcm if str(row.get("id")) == row_id), None)
    if row is None or not control_gaps.no_control(row):
        return False
    return _canonical_sha1(control_gaps.material(row)) == stored.get("gap_sha1")


def current_answer_exception(workspace: Workspace, observation: Mapping) -> bool:
    """Whether the answer an observation was raised from still says what it
    did: answered, an exception, and unchanged since."""

    stored = observation.get("answer") if isinstance(observation.get("answer"), Mapping) else {}
    answer_id = str(observation.get("execution_ref") or "").partition(":")[2]
    resolved = requirement_registers.resolve_answer(workspace, answer_id)
    if resolved is None or resolved[3] is None:
        return False
    record, requirement, column, cell = resolved
    if not requirement_registers.cell_stands(workspace, requirement, column, cell):
        return False
    material = requirement_registers.answer_material(record, requirement, column, cell)
    return _canonical_sha1(material) == stored.get("answer_sha1")


def cover_description(workspace: Workspace, observation: Mapping) -> str:
    """What an observation is ``covered_by``, in the words its support issue
    uses: a duplicate test's observation on the same row, or the row's own
    risk with no control, whose finding the exception is folded into."""

    cover_id = str(observation.get("covered_by") or "")
    cover = next((item for item in workspace.observations if str(item.get("id")) == cover_id), None)
    if cover is not None and cover.get("classification") == control_gaps.CLASSIFICATION:
        return (
            f"the row's missing-control observation {cover_id}: with no control, "
            "the exception is the risk occurring and is drafted in that finding"
        )
    return f"a duplicate test's observation {cover_id} on the same row"


def folded_control_gap_observations(
    workspace: Workspace, gap_observation_id: str
) -> list[dict]:
    """Completed exception observations folded into a missing-control finding.

    An incomplete test (for example a Document Test still awaiting review)
    on a missing-control row cannot be cited as a completed execution ref;
    filtering here keeps both the finding context and the committed finding
    from failing support validation for an incomplete supplementary test.
    """
    folded: list[dict] = []
    for item in workspace.observations:
        if (
            str(item.get("covered_by") or "") != gap_observation_id
            or item.get("outcome") != "exception"
        ):
            continue
        criterion = criteria.observation_ref(item)
        test_id = str(item.get("test_id") or "")
        execution_ref = str(item.get("execution_ref") or "")
        if not criterion or not execution_ref:
            continue
        if _reference_issues(
            workspace,
            {criterion},
            {test_id} if test_id else set(),
            [execution_ref],
        ):
            continue
        folded.append(item)
    return folded


def observation_support_issues(workspace: Workspace, observation: dict) -> list[str]:
    """Blockers a finding drafted from this observation would inherit.

    The finding executor derives every reference a draft carries from the
    observation — its RCM row, its test, its execution result — and then refuses
    the draft if those references do not hold up. That refusal happens *after*
    the model turn is spent, so the same question is worth asking before the
    unit is expanded: does the observation rest on a test that exists, belongs
    to the observation's row, and has finished?

    Only the subset of :func:`support_issues` computable without a draft. The
    narrative checks and the immutable evidence anchor need one and are absent
    here by design: they say the draft is incomplete, not that drafting it is
    futile.
    """
    criterion = criteria.observation_ref(observation)
    test_id = str(observation.get("test_id") or "")
    execution_ref = str(observation.get("execution_ref") or "")
    issues: list[str] = []
    if observation.get("covered_by"):
        issues.append(f"observation is covered by {cover_description(workspace, observation)}")
    if not criterion:
        issues.append("no criteria reference")
    if not test_id and not answered_only([execution_ref]):
        issues.append("no test reference")
    if not execution_ref:
        issues.append("no execution-result reference")
    issues.extend(
        _reference_issues(
            workspace,
            {criterion} if criterion else set(),
            {test_id} if test_id else set(),
            [execution_ref] if execution_ref else [],
        )
    )
    return list(dict.fromkeys(issues))


def support_issues(workspace: Workspace, item: dict) -> list[str]:
    """Return deterministic blockers to treating a draft as a formal finding."""
    issues = narrative_issues(workspace, item)
    criteria_refs = set(criteria.finding_refs(item))
    test_refs = {str(value) for value in item.get("test_refs") or []}
    if not criteria_refs:
        issues.append("no criteria reference")
    if not test_refs and not answered_only(item.get("execution_refs")):
        issues.append("no test reference")
    if not item.get("execution_refs"):
        issues.append("no execution-result reference")
    if not item.get("evidence_refs"):
        issues.append("no immutable evidence anchor")
    # Asked of the draft's own links, not of its observation's: a hand-authored
    # finding may cite a different test from the one the observation names, and
    # that citation is what has to hold up.
    issues.extend(
        _reference_issues(workspace, criteria_refs, test_refs, item.get("execution_refs"))
    )
    observation_id = str(item.get("source_observation_id") or "")
    if observation_id:
        observation = next(
            (
                value
                for value in workspace.observations
                if str(value.get("id") or "") == observation_id
            ),
            None,
        )
        if observation is None:
            issues.append(f"missing source observation {observation_id}")
        elif observation.get("outcome") != "exception":
            issues.append(f"source observation {observation_id} is not a current exception")
        elif observation.get("covered_by"):
            # A draft that already exists for a now-covered observation is not
            # silently kept: it duplicates the lead's finding, and the auditor
            # is told so here rather than finding two rows in the report.
            issues.append(
                f"source observation {observation_id} is covered by "
                f"{cover_description(workspace, observation)}"
            )
        elif observation.get("answer") and not current_answer_exception(workspace, observation):
            issues.append(
                f"source observation {observation_id}'s answer no longer records an exception"
            )
        elif observation.get("control_gap") and not current_control_gap(workspace, observation):
            issues.append(
                f"source observation {observation_id}'s row no longer shows the risk with no control"
            )
        elif observation.get("cycle_item_id"):
            test_id = str(observation.get("test_id") or "")
            test = doc_tests.load_test(workspace, test_id) if doc_tests.exists(workspace, test_id) else None
            cycle_item = next(
                (
                    value
                    for value in (test or {}).get("items") or []
                    if value.get("id") == observation.get("cycle_item_id")
                ),
                None,
            )
            if (
                test is None
                or cycle_item is None
                or not doc_tests.item_execution_current(test, cycle_item)
                or not doc_tests.item_disposition_current(test, cycle_item)
                or (cycle_item.get("disposition") or {}).get("state") != "exception"
            ):
                issues.append(
                    f"source observation {observation_id} no longer resolves to a current item exception"
                )
            else:
                definition_sha1 = cycle_vouching.cycle_definition_sha1(test)
                evaluation_sha1 = (cycle_item.get("evaluation") or {}).get("result_sha1")
                if observation.get("definition_sha1") != definition_sha1:
                    issues.append(f"source observation {observation_id} has a stale definition hash")
                if observation.get("evaluation_result_sha1") != evaluation_sha1:
                    issues.append(f"source observation {observation_id} has a stale evaluation hash")
    # A lead stands on every member's observation as well as its own. An
    # absorbed finding is never unsupported *for* being absorbed: its own
    # checks above still apply, and that is all.
    consolidation = item.get("consolidation") or {}
    if consolidation.get("role") == "lead":
        observations = {
            str(value.get("id") or ""): value for value in workspace.observations
        }
        by_id = {str(row.get("id")): row for row in workspace.findings}
        for member_id in consolidation.get("members") or []:
            member = by_id.get(str(member_id))
            if member is None:
                issues.append(f"absorbed finding {member_id} no longer exists")
                continue
            source_id = str(member.get("source_observation_id") or "")
            if not source_id:
                continue
            source = observations.get(source_id)
            if source is None:
                issues.append(f"absorbed finding {member_id} has no source observation")
            elif source.get("outcome") != "exception":
                issues.append(
                    f"absorbed finding {member_id}'s observation {source_id} is not a current exception"
                )
        # Members that were grouped before drafting have no finding of their
        # own; the lead stands on their observations directly.
        for source_id in consolidation.get("observations") or []:
            source = observations.get(str(source_id))
            if source is None:
                issues.append(f"member observation {source_id} no longer exists")
            elif source.get("outcome") != "exception":
                issues.append(f"member observation {source_id} is not a current exception")
    return list(dict.fromkeys(issues))


def add(workspace: Workspace, payload: dict, *, source: str = "manual") -> dict:
    if "status" in payload:
        raise WorkspaceError("Unknown finding field: status.")
    legacy = [field for field in LEGACY_NARRATIVE_FIELDS if field in payload]
    if legacy:
        raise WorkspaceError(
            f"Finding field '{legacy[0]}' is now a section of the finding narrative."
        )
    title = str(payload.get("title") or "").strip()
    if not title:
        raise WorkspaceError("Finding title is required.")
    if source not in SOURCES:
        raise WorkspaceError("Finding source is not supported.")
    criteria_refs, procedure_refs, test_refs = _validate_links(
        workspace,
        criteria.finding_refs(payload),
        payload.get("procedure_refs"),
        payload.get("test_refs"),
    )
    rcm_refs = criteria.ids_of_kind(criteria_refs, criteria.LEGACY_KIND)
    execution_refs = [
        str(value) for value in (payload.get("execution_refs") or []) if str(value).strip()
    ]
    evidence_values = list(payload.get("evidence_refs") or [])
    if not evidence_values and execution_refs:
        evidence_values = [
            anchor
            for value in execution_refs
            if (
                anchor := anchor_from_ref(
                    workspace, value, run_id=str(payload.get("agent_run_id") or "") or None
                )
            ) is not None
        ]
    # A changed source is the auditor's call to weigh, not a reason to refuse
    # the draft -- the same rule `update` already applies. `evidence_warnings`
    # and the report's `stale_evidence` check carry the signal instead.
    evidence_refs = validate_evidence(workspace, evidence_values, allow_changed=True)
    created = _now(workspace)
    item = {
        "id": str(payload.get("id") or f"F-{uuid.uuid4().hex[:6].upper()}"),
        "semantic_id": str(payload.get("semantic_id") or f"finding:{slugify(title)}"),
        "created_by": "agent" if source == "agent" else "user",
        "agent_run_id": str(payload.get("agent_run_id") or "") or None,
        "source_observation_id": str(payload.get("source_observation_id") or "") or None,
        "title": title,
        "severity": _severity(payload.get("severity")),
        # A finding with no narrative starts from the firm's own section
        # headings, so the auditor is never handed an empty box.
        "narrative": str(payload.get("narrative") or "").strip()
        or narrative_scaffold(workspace),
        "management_response": str(payload.get("management_response") or ""),
        "criteria_refs": criteria_refs,
        "rcm_refs": rcm_refs,
        "rcm_semantic_refs": rcm_semantic_refs(
            workspace, rcm_refs, payload.get("rcm_semantic_refs")
        ),
        "procedure_refs": procedure_refs,
        "test_refs": test_refs,
        # Not put through `_validate_links`: a retired duplicate is a stale
        # annotation, not a broken support link, and refusing the save would
        # lock the auditor out of the finding over it. See `covered_test_refs`.
        "covered_test_refs": [
            str(value)
            for value in dict.fromkeys(payload.get("covered_test_refs") or [])
            if str(value).strip()
        ],
        "execution_refs": execution_refs,
        "evidence_refs": evidence_refs,
        "cause_pending": bool(payload.get("cause_pending", False)),
        "auditor_confirmed": bool(payload.get("auditor_confirmed", False)) if source == "manual" else False,
        "source": source,
        "created": created,
        "updated": created,
    }
    # A group decided before drafting is written as its lead from the start.
    # Only the drafting path carries one; every other change to a finding's
    # consolidation goes through the merge routes.
    consolidation = payload.get("consolidation")
    if source == "agent" and isinstance(consolidation, dict) and consolidation.get("role") == "lead":
        item["consolidation"] = dict(consolidation)
    # A run's commit brings its own provenance block; a finding an auditor
    # raises is theirs.
    if payload.get("provenance"):
        item["provenance"] = dict(payload["provenance"])
    elif source != "agent":
        item["provenance"] = artifact_provenance.authored_by_person(user_id=_editor_id())
    if any(row.get("id") == item["id"] for row in workspace.findings):
        raise WorkspaceError(f"Finding '{item['id']}' already exists.")
    if item["auditor_confirmed"]:
        issues = support_issues(workspace, item)
        if issues:
            raise WorkspaceError(
                "A finding cannot be auditor-confirmed: " + "; ".join(issues) + "."
            )
        item["confirmed_by_kind"] = "auditor"
        item["confirmed_at"] = created
        _record_confirmed_content(item)
    workspace.findings.append(item)
    workspace.save()
    return item


def update(
    workspace: Workspace,
    finding_id: str,
    changes: dict,
    *,
    agent: bool = False,
    run_id: str | None = None,
) -> dict:
    item = _record(workspace, finding_id)
    allowed = {
        "title", "severity", "narrative", "management_response", "rcm_refs",
        "criteria_refs", "procedure_refs", "test_refs", "execution_refs", "evidence_refs",
        "cause_pending", "auditor_confirmed",
    }
    legacy = [field for field in LEGACY_NARRATIVE_FIELDS if field in changes]
    if legacy:
        raise WorkspaceError(
            f"Finding field '{legacy[0]}' is now a section of the finding narrative."
        )
    unknown = set(changes) - allowed
    if unknown:
        raise WorkspaceError(f"Unknown finding field: {sorted(unknown)[0]}.")
    if "title" in changes and not str(changes["title"] or "").strip():
        raise WorkspaceError("Finding title is required.")
    if "severity" in changes:
        changes = {**changes, "severity": _severity(changes["severity"])}
    if {"rcm_refs", "criteria_refs", "procedure_refs", "test_refs"} & set(changes):
        criteria_refs, procedure_refs, test_refs = _validate_links(
            workspace,
            _changed_criteria(item, changes),
            changes.get("procedure_refs", item.get("procedure_refs")),
            changes.get("test_refs", item.get("test_refs")),
            existing=item,
        )
        rcm_refs = criteria.ids_of_kind(criteria_refs, criteria.LEGACY_KIND)
        changes = {
            **changes,
            "criteria_refs": criteria_refs,
            "rcm_refs": rcm_refs,
            # Derived, never patched: the semantic refs follow the row refs,
            # and a semantic ref kept from a row that has gone stays kept.
            "rcm_semantic_refs": rcm_semantic_refs(
                workspace, rcm_refs, item.get("rcm_semantic_refs")
            ),
            "procedure_refs": procedure_refs,
            "test_refs": test_refs,
        }
    if "evidence_refs" in changes:
        # A finding retains the source hash it was drafted from. A later test or
        # document change must be visible to the auditor, but must not prevent
        # them from confirming the finding after considering that warning.
        changes = {
            **changes,
            "evidence_refs": validate_evidence(
                workspace, changes["evidence_refs"], allow_changed=True
            ),
        }
    candidate = {**item, **changes}
    candidate["auditor_confirmed"] = bool(candidate.get("auditor_confirmed"))
    candidate["cause_pending"] = bool(candidate.get("cause_pending"))
    if candidate["auditor_confirmed"]:
        if str((item.get("consolidation") or {}).get("role") or "") == "absorbed":
            raise WorkspaceError(
                f"Finding '{finding_id}' is absorbed into "
                f"'{item['consolidation'].get('into')}' and is reported there; "
                "restore it before confirming it on its own."
            )
        issues = support_issues(workspace, candidate)
        if issues:
            raise WorkspaceError(
                "A finding cannot be auditor-confirmed: " + "; ".join(issues) + "."
            )
    was_confirmed = bool(item.get("auditor_confirmed"))
    # Confirming and the open-cause flag are the auditor's judgement about the
    # finding (sign-off), not an edit of what it says.
    if set(changes) - {"auditor_confirmed", "cause_pending"}:
        if agent:
            item["provenance"] = artifact_provenance.edited_by_run(item, run_id=run_id)
        else:
            item["provenance"] = artifact_provenance.edited_by_person(
                item, user_id=_editor_id()
            )
    for key, value in changes.items():
        if key in (
            "rcm_refs", "criteria_refs", "rcm_semantic_refs", "procedure_refs",
            "test_refs", "execution_refs", "evidence_refs",
        ):
            item[key] = value
        elif key in ("cause_pending", "auditor_confirmed"):
            item[key] = bool(value)
        else:
            item[key] = str(value or "")
    if "auditor_confirmed" in changes:
        if not item["auditor_confirmed"]:
            clear_confirmation(item)
        elif not was_confirmed or item.get("confirmed_by_kind") == "agent":
            # Saving a finding with the box ticked is the auditor's own
            # confirmation, and it replaces a run's: a finding a run confirmed
            # in auto mode is reviewed exactly when a person confirms it again.
            item["confirmed_by_kind"] = "auditor"
            item["confirmed_by"] = _editor_id()
            item["confirmed_at"] = _now(workspace)
            _record_confirmed_content(item)
    if item.get("created_by") == "agent":
        item["created_by"] = "user"
    item["updated"] = _now(workspace)
    workspace.save()
    return item


#: Who a confirmation came from. A finding the auditor confirmed and one an
#: auto-mode run confirmed reach the report the same way; the record keeps
#: which it was so the report and the record can say so.
CONFIRMATION_KINDS = ("auditor", "agent")
_CONFIRMATION_FIELDS = ("confirmed_by", "confirmed_by_kind", "confirmed_at", "confirmed_sha1")


def clear_confirmation(item: dict) -> None:
    item["auditor_confirmed"] = False
    for key in _CONFIRMATION_FIELDS:
        item.pop(key, None)


def _record_confirmed_content(item: dict) -> None:
    """What the finding said when it was confirmed (framework 1e), so an edit
    afterwards reads as changed since confirmation."""

    from .sign_off import finding_sha1

    item["confirmed_sha1"] = finding_sha1(item)


def withdraw_confirmation(workspace: Workspace, finding_id: str) -> dict:
    """A person withdraws a confirmation: the finding is a draft again, and
    leaves the report. Nothing it says changes."""

    item = _record(workspace, finding_id)
    clear_confirmation(item)
    item["updated"] = _now(workspace)
    workspace.save()
    return item


def confirm(
    workspace: Workspace,
    finding_id: str,
    *,
    confirmed_by: str,
    confirmed_by_kind: str,
    persist: bool = True,
) -> dict:
    """Confirm one finding for reporting on behalf of ``confirmed_by``.

    The run's path to confirmation. Unlike :func:`update` it changes nothing
    but the confirmation: a run confirming a finding has not authored it, so
    ``created_by`` keeps saying who wrote it. The same deterministic checks
    hold — an absorbed finding is reported through its lead, and a finding
    with support issues is a draft whoever confirms it.
    """
    if confirmed_by_kind not in CONFIRMATION_KINDS:
        raise WorkspaceError("Finding confirmation kind is not supported.")
    item = _record(workspace, finding_id)
    if str((item.get("consolidation") or {}).get("role") or "") == "absorbed":
        raise WorkspaceError(
            f"Finding '{finding_id}' is absorbed into "
            f"'{item['consolidation'].get('into')}' and is reported there."
        )
    issues = support_issues(workspace, item)
    if issues:
        raise WorkspaceError(
            "A finding cannot be confirmed: " + "; ".join(issues) + "."
        )
    item["auditor_confirmed"] = True
    item["confirmed_by"] = str(confirmed_by or "") or None
    item["confirmed_by_kind"] = confirmed_by_kind
    item["confirmed_at"] = _now(workspace)
    item["updated"] = item["confirmed_at"]
    _record_confirmed_content(item)
    if persist:
        workspace.save()
    return item


def confirm_many(
    workspace: Workspace,
    finding_ids: list[str] | None = None,
    *,
    confirmed_by: str | None = None,
    confirmed_by_kind: str = "auditor",
) -> dict:
    """Confirm multiple findings in one pass with a single workspace save.

    Incomplete or absorbed findings are skipped with their deterministic
    reason rather than aborting the batch, matching the UI's Confirm-all rule.
    """
    if finding_ids is None:
        targets = [
            str(item.get("id") or "")
            for item in workspace.findings
            if not item.get("auditor_confirmed")
            and str((item.get("consolidation") or {}).get("role") or "") != "absorbed"
        ]
    else:
        targets = list(dict.fromkeys(str(value).strip() for value in finding_ids if str(value).strip()))
    actor = _editor_id() if confirmed_by is None else str(confirmed_by)
    confirmed: list[str] = []
    skipped: list[dict[str, str]] = []
    with doc_tests.request_cache_scope():
        for finding_id in targets:
            try:
                confirm(
                    workspace,
                    finding_id,
                    confirmed_by=actor,
                    confirmed_by_kind=confirmed_by_kind,
                    persist=False,
                )
                confirmed.append(finding_id)
            except WorkspaceError as error:
                skipped.append({"id": finding_id, "reason": str(error)})
        if confirmed:
            workspace.save()
    return {"confirmed": confirmed, "skipped": skipped}


def reaffirm_evidence(
    workspace: Workspace, finding_id: str, evidence_id: str | None = None
) -> dict:
    """Re-pin a finding's evidence anchors to what their sources hash to now.

    A stale anchor is not a defect to be cleared away: it says the run the
    narrative was drafted against has moved. The auditor settles it by reading
    the condition against the current run and saying so, and saying so *is*
    rewriting the hash the finding was drafted from — the same act
    ``validate_evidence`` records when evidence is first attached. Doing it
    here rather than in the client keeps the hash and its definition in one
    place; the browser has no way to compute an evidentiary projection.
    """
    item = _record(workspace, finding_id)
    anchors = item.get("evidence_refs") or []
    targets = [
        anchor
        for anchor in anchors
        if not evidence_id or str(anchor.get("id")) == evidence_id
    ]
    if evidence_id and not targets:
        raise WorkspaceError(f"Evidence anchor '{evidence_id}' is not on finding '{finding_id}'.")
    for anchor in targets:
        resolved = artifact(
            workspace, str(anchor.get("source_kind")), str(anchor.get("source_id"))
        )
        if resolved is None:
            raise WorkspaceError(
                f"Evidence source '{anchor.get('source_kind')}:{anchor.get('source_id')}'"
                " no longer exists, so it cannot be re-affirmed."
            )
        anchor["source_sha1"] = resolved["sha1"]
    item["updated"] = _now(workspace)
    workspace.save()
    return item


def remove(workspace: Workspace, finding_id: str) -> None:
    """Delete a finding that stands on its own.

    A consolidation is taken apart before either side of it is deleted. An
    absorbed finding is the record of what its control showed and is reported
    under its lead; deleting it leaves the lead naming a member that no longer
    exists, which fails the lead's support check and drops it from the report.
    A lead deleted with members still absorbed strands them pointing at nothing.
    An agent once read absorbed findings as duplicates and deleted five.
    """
    from . import finding_consolidation

    item = _record(workspace, finding_id)
    consolidation = item.get("consolidation") or {}
    if finding_consolidation.is_absorbed(item):
        raise WorkspaceError(
            f"Finding '{finding_id}' is absorbed into '{consolidation.get('into')}' and is kept "
            "as the record of what its control showed; it is reported under that finding, "
            "not as a duplicate. Restore it from the consolidation before deleting it."
        )
    members = [value for value in consolidation.get("members") or [] if value]
    if finding_consolidation.is_lead(item) and members:
        raise WorkspaceError(
            f"Finding '{finding_id}' leads a consolidation of {', '.join(members)}; "
            "restore those findings before deleting it."
        )
    workspace.findings.remove(item)
    workspace.save()


# --------------------------------------------------------------------------- #
# Consolidation: one finding leads, the rest are absorbed, nothing is deleted
# --------------------------------------------------------------------------- #
_SEVERITY_RANK = {name: index for index, name in enumerate(SEVERITIES)}


def _union(*groups: object) -> list[str]:
    return list(dict.fromkeys(str(value) for values in groups for value in (values or [])))


def _anchor_key(anchor: dict) -> str:
    return str(anchor.get("id") or "") or (
        f"{anchor.get('source_kind')}:{anchor.get('source_id')}:{anchor.get('page')}:{anchor.get('field')}"
    )


def observation_references(
    workspace: Workspace, observation: dict, *, run_id: str | None = None
) -> dict:
    """The references a finding drafted from this observation carries.

    Every one is derived from the observation — its row, its test, its
    execution result and the immutable anchor on that result — so a finding
    standing on several observations is the union of these, whichever path
    joined them: a group decided before drafting, or a merge of drafts.
    """
    criterion = criteria.observation_ref(observation)
    rcm_ids = criteria.ids_of_kind([criterion], criteria.LEGACY_KIND)
    test_id = str(observation.get("test_id") or "")
    execution_ref = str(observation.get("execution_ref") or "")
    evidence = list(observation.get("evidence_refs") or [])
    anchor = anchor_from_ref(workspace, execution_ref, run_id=run_id) if execution_ref else None
    if anchor:
        evidence.append(anchor)
    return {
        "criteria_refs": [criterion] if criterion else [],
        "rcm_refs": rcm_ids,
        "rcm_semantic_refs": rcm_semantic_refs(
            workspace, rcm_ids, [observation.get("rcm_semantic_id")]
        ),
        "test_refs": [test_id] if test_id else [],
        "covered_test_refs": covered_test_refs(workspace, str(observation.get("id") or "")),
        "execution_refs": [execution_ref] if execution_ref else [],
        "evidence_refs": list({_anchor_key(value): value for value in evidence}.values()),
    }


def union_references(item: dict, *sources: dict) -> None:
    """Fold each source's references into ``item``, keeping ``item``'s first."""
    for key in ("rcm_refs", "test_refs", "covered_test_refs", "execution_refs", "procedure_refs"):
        if key in item or any(key in source for source in sources):
            item[key] = _union(item.get(key), *(source.get(key) for source in sources))
    # Read through the interface, so a source written before 4c — bare
    # ``rcm_refs`` only — still contributes its criteria.
    criteria.sync_finding_refs(
        item,
        criteria.normalize_many(
            [*criteria.finding_refs(item), *(ref for source in sources for ref in criteria.finding_refs(source))]
        ),
    )
    item["covered_test_refs"] = [
        value for value in item.get("covered_test_refs") or [] if value not in set(item.get("test_refs") or [])
    ]
    anchors: dict[str, dict] = {}
    for source in (item, *sources):
        for anchor in source.get("evidence_refs") or []:
            anchors.setdefault(_anchor_key(anchor), anchor)
    item["evidence_refs"] = list(anchors.values())


def consolidate(
    workspace: Workspace,
    *,
    finding_ids: list[str] | tuple[str, ...],
    lead_id: str,
    relation: str,
    group_id: str | None = None,
    basis: str | None = None,
    title: str | None = None,
    root_cause_hypothesis: str | None = None,
    decided_by: str = "auditor",
    include_confirmed: bool = False,
    observation_ids: list[str] | tuple[str, ...] = (),
) -> dict:
    """Merge several findings into one lead; mark, never delete, the rest.

    The lead takes the union of every member's references and the highest
    severity among them; its narrative is left as it was and redrafted by the
    finding worker from every member observation in a separate, scoped run.
    Absorbed findings stay on disk as the record of what their control showed
    — they leave the report, not the workspace — and carry ``into`` so the
    lead can list them as supporting procedures. Both sides lose
    ``auditor_confirmed``: a merged finding is a new statement nobody has yet
    confirmed.

    ``observation_ids`` are members that were never drafted — a group decided
    after some of its observations had findings and others did not. They join
    the lead by reference under ``consolidation.observations``, with no
    finding of their own to absorb.

    A confirmed member is refused unless the caller passes
    ``include_confirmed``; the UI asks first.
    """
    from . import finding_consolidation

    ids = _union(finding_ids)
    extra_observations = [
        value for value in _union(observation_ids)
        if value and value not in {
            str(item.get("source_observation_id") or "")
            for item in workspace.findings
            if str(item.get("id")) in ids
        }
    ]
    if len(ids) + len(extra_observations) < 2:
        raise WorkspaceError("A consolidation needs at least two findings.")
    if not ids:
        raise WorkspaceError("A consolidation needs a drafted finding to lead it.")
    lead_id = str(lead_id or "")
    if lead_id not in ids:
        raise WorkspaceError("The lead finding must be one of the findings consolidated.")
    if relation not in finding_consolidation.RELATIONS:
        raise WorkspaceError(f"Unknown consolidation relation '{relation}'.")
    members = [_record(workspace, value) for value in ids]
    for item in members:
        if finding_consolidation.is_absorbed(item):
            raise WorkspaceError(
                f"Finding '{item['id']}' is already absorbed into "
                f"'{(item.get('consolidation') or {}).get('into')}'."
            )
        if item.get("auditor_confirmed") and not include_confirmed:
            raise WorkspaceError(
                f"Finding '{item['id']}' is auditor-confirmed; confirm that it may be consolidated."
            )
    lead = next(item for item in members if item["id"] == lead_id)
    absorbed = [item for item in members if item["id"] != lead_id]
    # A lead that already holds members keeps them: consolidating a lead
    # again widens its group rather than starting a second one.
    previous_members = list((lead.get("consolidation") or {}).get("members") or [])
    all_members = _union(previous_members, [item["id"] for item in absorbed])
    group = str(group_id or finding_consolidation.group_id([lead_id, *all_members]))
    basis_value = str(basis or finding_consolidation.basis_sha1(workspace))
    now = _now(workspace)
    decision = {
        "group_id": group,
        "relation": relation,
        "basis_sha1": basis_value,
        "decided_by": decided_by,
        "decided_at": now,
    }
    by_observation = {str(value.get("id") or ""): value for value in workspace.observations}
    missing = [value for value in extra_observations if value not in by_observation]
    if missing:
        raise WorkspaceError(f"Observation '{missing[0]}' not found.")
    observation_sources = [
        observation_references(workspace, by_observation[value]) for value in extra_observations
    ]
    sources = [*absorbed, *observation_sources]
    union_references(lead, *sources)
    lead["rcm_semantic_refs"] = rcm_semantic_refs(
        workspace,
        lead["rcm_refs"],
        _union(lead.get("rcm_semantic_refs"), *(item.get("rcm_semantic_refs") for item in sources)),
    )
    lead["severity"] = min(
        (str(item.get("severity") or "medium") for item in members),
        key=lambda value: _SEVERITY_RANK.get(value, len(SEVERITIES)),
    )
    if str(title or "").strip():
        lead["title"] = str(title).strip()
    # The proposed title and hypothesis travel on the lead so the redraft can
    # be briefed with what the auditor accepted, without a second lookup into
    # the suggestion set.
    lead["consolidation"] = {
        **decision,
        "role": "lead",
        "members": all_members,
        "observations": _union(
            (lead.get("consolidation") or {}).get("observations"), extra_observations
        ),
        "proposed_title": str(title or "").strip() or str(lead.get("title") or ""),
        "root_cause_hypothesis": str(root_cause_hypothesis or "").strip(),
        # Until the finding worker has redrafted the lead from every member
        # observation, its narrative is still the one draft's.
        "narrative_pending": True,
    }
    clear_confirmation(lead)
    lead["updated"] = now
    for item in absorbed:
        item["consolidation"] = {**decision, "role": "absorbed", "into": lead_id}
        clear_confirmation(item)
        item["updated"] = now
    workspace.save()
    return lead


def unconsolidate(workspace: Workspace, finding_id: str) -> dict:
    """Restore an absorbed finding to a draft and drop it from its lead.

    The lead keeps the references it took — they are still true of the lead's
    condition — and loses only the member. A lead left with no members stops
    being one.
    """
    from . import finding_consolidation

    item = _record(workspace, finding_id)
    if not finding_consolidation.is_absorbed(item):
        raise WorkspaceError(f"Finding '{finding_id}' is not absorbed into another finding.")
    lead_id = str((item.get("consolidation") or {}).get("into") or "")
    lead = next((row for row in workspace.findings if row.get("id") == lead_id), None)
    now = _now(workspace)
    if lead is not None and finding_consolidation.is_lead(lead):
        remaining = [
            value
            for value in (lead.get("consolidation") or {}).get("members") or []
            if str(value) != finding_id
        ]
        if remaining:
            lead["consolidation"] = {**lead["consolidation"], "members": remaining}
        else:
            lead.pop("consolidation", None)
        lead["updated"] = now
    item.pop("consolidation", None)
    clear_confirmation(item)
    item["updated"] = now
    workspace.save()
    return item


def consolidation_members(workspace: Workspace, lead: dict) -> list[dict]:
    """The absorbed findings a lead carries, in the order they were absorbed."""
    by_id = {str(row.get("id")): row for row in workspace.findings}
    return [
        by_id[str(value)]
        for value in (lead.get("consolidation") or {}).get("members") or []
        if str(value) in by_id
    ]


def consolidation_observation_ids(workspace: Workspace, lead: dict) -> list[str]:
    """Every member observation a lead stands on besides its own.

    The absorbed findings' source observations, then the observations that
    joined the lead without ever being drafted — the members of a group decided
    before drafting. Together they are what a redraft of the lead reads.
    """
    own = str(lead.get("source_observation_id") or "")
    values = [
        str(member.get("source_observation_id") or "")
        for member in consolidation_members(workspace, lead)
    ]
    values.extend(
        str(value) for value in (lead.get("consolidation") or {}).get("observations") or []
    )
    return [value for value in dict.fromkeys(values) if value and value != own]


def anchor_from_ref(workspace: Workspace, value: str, *, run_id: str | None = None) -> dict | None:
    kind, separator, source_id = str(value or "").partition(":")
    if not separator:
        return None
    # Agent artifacts call validation objects "ruleset" and document tests
    # "doctest"; accept the plural spelling defensively.
    kind = {"rulesets": "ruleset", "analyses": "analysis", "doc_test": "doctest"}.get(kind, kind)
    resolved = artifact(workspace, kind, source_id)
    if resolved is None:
        return None
    return normalize_anchor(
        {
            "source_kind": kind,
            "source_id": source_id,
            "source_sha1": resolved["sha1"],
            "generated_by": run_id,
        },
        require_hash=True,
    )


def promote(workspace: Workspace, run_id: str, agent_finding_id: str) -> dict:
    run = agent_store.load_run(workspace, run_id)
    source = next(
        (row for row in run.get("findings") or [] if str(row.get("id")) == agent_finding_id),
        None,
    )
    if source is None:
        raise WorkspaceError(f"Agent finding '{agent_finding_id}' not found in run '{run_id}'.")
    semantic_id = f"finding:run:{run_id}:{agent_finding_id}"
    existing = next((row for row in workspace.findings if row.get("semantic_id") == semantic_id), None)
    if existing:
        return existing
    anchors = [
        anchor
        for value in source.get("evidence_refs") or []
        if (anchor := anchor_from_ref(workspace, str(value), run_id=run_id)) is not None
    ]
    statement = str(source.get("statement") or "").strip()
    return add(
        workspace,
        {
            "semantic_id": semantic_id,
            "agent_run_id": run_id,
            "title": statement[:120] or "Promoted agent observation",
            "severity": source.get("severity") or "medium",
            # The run's statement is what was observed, so it seeds the first
            # section; the remaining sections stay open for the auditor.
            "narrative": narrative_scaffold(workspace, first_section=statement),
            "evidence_refs": anchors,
        },
        source="promoted",
    )


def rollups(workspace: Workspace) -> dict:
    """Findings counted by what they cite. ``by_criterion`` is keyed by typed
    criteria refs; ``by_rcm`` is its RCM part under bare row ids, which the
    matrix grid still reads."""
    by_criterion: dict[str, list[dict]] = {}
    by_rcm: dict[str, list[dict]] = {}
    by_procedure: dict[str, list[dict]] = {}
    by_test: dict[str, list[dict]] = {}
    for item in workspace.findings:
        summary = {key: item.get(key) for key in ("id", "title", "severity")}
        for ref in criteria.finding_refs(item):
            by_criterion.setdefault(ref, []).append(summary)
            kind, item_id = criteria.parse(ref)
            if kind == criteria.LEGACY_KIND:
                by_rcm.setdefault(item_id, []).append(summary)
        for ref in item.get("procedure_refs") or []:
            by_procedure.setdefault(ref, []).append(summary)
        for ref in item.get("test_refs") or []:
            by_test.setdefault(ref, []).append(summary)
    return {
        "by_criterion": by_criterion,
        "by_rcm": by_rcm,
        "by_test": by_test,
        "by_procedure": by_procedure,
    }
