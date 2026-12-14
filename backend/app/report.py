"""Evidence-linked audit-report generation, reconciliation, and quality checks."""

from __future__ import annotations

import difflib
import hashlib
import itertools
import json
import re
from collections.abc import Callable
from datetime import datetime, timezone
from urllib.parse import quote

from . import (
    apm_analytics,
    column_coverage,
    control_gaps,
    criteria,
    data_tests,
    debug_store,
    doc_tests,
    llm,
    rcm_execution,
    requirement_registers,
    templates_store,
)
from .text import counted, verb
from .documents import append_activity
from . import finding_consolidation
from .findings import CAUSE_SECTION_KEYS, artifact, support_issues
from .workspaces import Workspace, WorkspaceError


class _Criteria:
    """The criteria in scope, read once through the interface, with the test
    records behind each item's procedures — the report projects the records,
    and the interface names them by reference."""

    def __init__(
        self,
        workspace: Workspace,
        document_tests: rcm_execution.DocumentTestIndex,
    ) -> None:
        # Only the files the engagement draws its criteria from: a register
        # kept for reference is not reported against.
        self.items = criteria.items(
            workspace, document_tests=document_tests, files=criteria.sources(workspace)
        )
        self.records = {
            **{f"datatest:{item['id']}": item for item in workspace.data_tests},
            **{f"doctest:{item['id']}": item for item in document_tests.tests},
        }

    def tests(self, item: criteria.Item) -> list[dict]:
        """Every durable test linked to one item, in a stable order."""
        return sorted(
            (self.records[ref] for ref in item.procedure_refs if ref in self.records),
            key=lambda record: str(record.get("id") or ""),
        )

    def of_kind(self, kind: str) -> list[criteria.Item]:
        return [item for item in self.items if item.kind == kind]


#: Requirements not met, or partly met, the conclusion call is shown by name.
_CONCLUSION_REQUIREMENT_LIMIT = 25


def _requirement(workspace: Workspace, item: criteria.Item) -> tuple[dict, dict] | None:
    if item.kind != requirement_registers.CRITERIA_KIND:
        return None
    register_id, requirement_id = requirement_registers.split_id(item.id)
    register = requirement_registers.find(workspace, register_id)
    requirement = requirement_registers.find_item(register, requirement_id) if register else None
    return (register, requirement) if requirement is not None else None


def _answered(workspace: Workspace, item: criteria.Item) -> bool:
    """Whether a person answered this criterion during the work: a
    requirement whose answer columns carry a result. A gap assessment's
    coverage verdict is not an answer: it read the policies, not what was
    done under them, and counted as one it told the report a regulation
    assessed against two policies was "answered during fieldwork"."""

    found = _requirement(workspace, item)
    return found is not None and requirement_registers.answered_in_fieldwork(*found)


def _assessed_for_design(workspace: Workspace, item: criteria.Item) -> bool:
    found = _requirement(workspace, item)
    return found is not None and requirement_registers.assessed_for_design(workspace, *found)


def _coverage(workspace: Workspace, in_scope: _Criteria) -> dict:
    """What the work concluded on, whatever the criteria are and however each
    was concluded: controls by their tests, requirements by the auditor's
    answers or their tests.

    The report used to count only matrix rows and tests. Over a checklist
    audit — every requirement answered on the visit, no matrix, no test —
    that read as an engagement with no operating evidence at all, and the
    drafting calls said so.
    """

    requirements = in_scope.of_kind(requirement_registers.CRITERIA_KIND)
    requirement_results = {state: 0 for state in criteria.RESULT_STATES}
    for item in requirements:
        if item.result.state in requirement_results:
            requirement_results[item.result.state] += 1
    return {
        "criteria": len(in_scope.items),
        "concluded": sum(item.result.concluded for item in in_scope.items),
        "controls": len(in_scope.of_kind("rcm")),
        # Rows whose risk the matrix shows no control for: counted apart, so
        # a risk nobody controls is never read as a control tested.
        "risks_without_control": len(control_gaps.gap_rows(
            row for row in workspace.rcm
            if str(row.get("id")) in {item.id for item in in_scope.of_kind("rcm")}
        )),
        "requirements": len(requirements),
        "requirements_answered": sum(_answered(workspace, item) for item in requirements),
        "requirements_assessed_for_design": sum(
            _assessed_for_design(workspace, item) for item in requirements
        ),
        "requirements_tested": sum(bool(item.procedures) for item in requirements),
        # Read in the policies and nothing else: neither answered on a visit
        # nor tested. Their operation is the one limitation the work states.
        "requirements_design_only": sum(
            _assessed_for_design(workspace, item)
            and not _answered(workspace, item)
            and not item.procedures
            for item in requirements
        ),
        "requirement_results": requirement_results,
    }


def _design_only_limitation(coverage: dict | None) -> list[str]:
    """The limitation a design assessment carries, stated once.

    With nothing recorded against a test, the opening wrote its own
    limitations from what the context lacked — "operating evidence was not
    supplied", "transaction populations were not supplied" — over a scope that
    already said the work read policies for design. What such work leaves
    open is one thing, and it is said once.
    """

    count = int((coverage or {}).get("requirements_design_only") or 0)
    if not count:
        return []
    return [
        f"{counted(count, 'requirement')} {verb(count, 'was', 'were')} assessed against "
        "the policies for design only: whether "
        f"{verb(count, 'it is', 'they are')} met in operation was not tested."
    ]

_PLANNING_FIELDS = ("objective", "entity", "period", "scope", "materiality")

# The engagement ratings, most to least favourable. The draft assigns one; the
# recorded evidence decides how favourable it is allowed to be.
RATINGS = ("satisfactory", "fair", "marginal", "unsatisfactory")
_SEVERITY_RANK = {"critical": 0, "high": 1, "medium": 2, "low": 3, "info": 4}
# The severities the executive Key Findings table carries. Senior management is
# deciding where to direct attention, not reading the whole population.
KEY_FINDING_SEVERITIES = ("critical", "high")

# The report has two levels but the template declares one flat list of sections.
# The detail section is the boundary: every section before it is rendered as a
# sub-part of an inserted executive-summary heading. A firm therefore reorders
# or renames the sub-parts without having to restate the two-level structure.
EXECUTIVE_SUMMARY_HEADING = "Executive Summary"
_DETAIL_SECTION_KEY = "detailed findings"
_CONCLUSION_SECTION_KEY = "audit conclusion"
_KEY_FINDINGS_SECTION_KEY = "key findings"
_SUMMARY_SECTION_KEY = "summary of findings"
_INTRODUCTION_SECTION_KEY = "introduction"
_SCOPE_SECTION_KEY = "objective and scope"
_DEFAULT_HEADINGS = (
    "Introduction", "Objective and Scope", "Audit Conclusion",
    "Key Findings", "Summary of Findings", "Detailed Findings",
)
# The severities the summary table counts, in column order.
_SUMMARY_SEVERITIES = ("critical", "high", "medium", "low")
_UNWRITTEN_SECTION = "Content to be completed by the auditor."
# How many recorded limitations the deterministic draft lists before it counts
# the rest. Limitations are recorded per test, so a thinly evidenced engagement
# restates the same few gaps many times over.
_SCOPE_LIMITATION_LIMIT = 6
# How alike two finding titles must be before the pair is worth an auditor's
# attention. Set to catch a restatement, not a shared subject: across the
# procurement engagement the one true duplicate pair scores 0.88 and the next
# closest unrelated pair 0.58, so the gap is wide and this sits inside it.
_DUPLICATE_TITLE_RATIO = 0.75
_PRELIMINARY_BANNER = (
    "> **Preliminary working draft:** fieldwork, evidence, review, or auditor "
    "judgment remains open. This document is not a final audit opinion."
)
# A rating is claimed either in bold or after the word "rating". Both forms are
# required to carry the word itself, because "fair" is ordinary English and a
# looser pattern would raise an error on prose that assigns nothing. The bold
# form admits one closing punctuation mark inside the asterisks: a conclusion
# opening "**Unsatisfactory.**" assigns that rating, and reading it as no claim
# drew the report as unrated and let an overstated rating pass the check below.
_RATING_CLAIM = re.compile(
    r"\*\*\s*(satisfactory|fair|marginal|unsatisfactory)\s*[.:;,!]?\s*\*\*"
    r"|\brating\b[^A-Za-z0-9]{0,12}(satisfactory|fair|marginal|unsatisfactory)\b",
    re.IGNORECASE,
)


#: A conclusion saying the engagement issues no rating. Read only by
#: ``stated_rating`` (the annual plan's view of a linked audit); the report's
#: own checks keep ``_RATING_CLAIM``, whose four opinions they reconcile.
_NOT_RATED_CLAIM = re.compile(
    r"\brating\b[^A-Za-z0-9]{0,12}(?:n/a|not\s+rated|not\s+applicable)(?![A-Za-z0-9])"
    r"|\*\*\s*(?:not\s+rated|rating\s*:?\s*n/a)\s*[.:;,!]?\s*\*\*",
    re.IGNORECASE,
)


def stated_rating(workspace: Workspace) -> str | None:
    """Return the overall engagement rating stated in the audit report, if any.

    Reads the ``Audit Conclusion`` section first so incidental prose elsewhere
    cannot shadow the conclusion, falling back to the full report text.
    """
    text = str(hydrate(workspace).get("markdown") or "")
    if not text.strip():
        return None
    # Search inside the Audit Conclusion section first if present
    conclusion_match = re.search(
        r"^#{1,6}\s+Audit\s+Conclusion\s*$(.*?)(?=^#{1,6}\s+|\Z)",
        text,
        re.IGNORECASE | re.MULTILINE | re.DOTALL,
    )
    target = conclusion_match.group(1) if conclusion_match else text
    claim = _RATING_CLAIM.search(target) or (_RATING_CLAIM.search(text) if conclusion_match else None)
    if not claim:
        not_rated = _NOT_RATED_CLAIM.search(target) or (
            _NOT_RATED_CLAIM.search(text) if conclusion_match else None
        )
        return "N/A" if not_rated else None
    found = next((value for value in claim.groups() if value is not None), "")
    return found.strip().title() if found else None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def hydrate(workspace: Workspace) -> dict:
    defaults = {
        "markdown": "",
        "generated_markdown": "",
        "generated_at": None,
        "generated_by_run": None,
        "edited": False,
        "updated": None,
        "generation_warnings": [],
        "workflow_parent_sha1": None,
        # Who generated it and from what (framework 1c); outside the material
        # projection, so carrying it changes no hash.
        "provenance": None,
    }
    stored = workspace.report or {}
    current = {**defaults, **{key: stored[key] for key in defaults if key in stored}}
    # Both bodies are upgraded together: `edited` is derived by comparing them,
    # so rewriting one and not the other would report an auditor edit that
    # nobody made.
    for key in ("markdown", "generated_markdown"):
        current[key] = _upgrade_legacy_finding_links(workspace.id, current[key])
    return current


def _safe_finding(item: dict, workspace: Workspace | None = None) -> dict:
    consolidation = dict(item.get("consolidation") or {})
    supporting = []
    if workspace is not None and consolidation.get("role") == "lead":
        # The members, as the report lists them under the lead: the procedures
        # that observed the same issue, by title and test. An absorbed finding
        # names itself; an observation grouped before drafting never had a
        # finding, so it is named by its test.
        by_id = {str(row.get("id")): row for row in workspace.findings}
        supporting = [
            {
                "id": str(member["id"]),
                "title": str(member.get("title") or ""),
                "severity": str(member.get("severity") or ""),
                "test_refs": [str(value) for value in member.get("test_refs") or []],
            }
            for value in consolidation.get("members") or []
            if (member := by_id.get(str(value))) is not None
        ]
        observations = {str(row.get("id")): row for row in workspace.observations}
        titles = {str(row.get("id")): str(row.get("title") or "") for row in workspace.data_tests}
        for value in consolidation.get("observations") or []:
            observation = observations.get(str(value))
            if observation is None:
                continue
            test_id = str(observation.get("test_id") or "")
            if test_id and test_id not in titles and doc_tests.exists(workspace, test_id):
                titles[test_id] = str(doc_tests.load_test(workspace, test_id).get("title") or "")
            supporting.append({
                "id": str(value),
                "title": titles.get(test_id) or str(observation.get("summary") or test_id),
                "severity": "",
                "test_refs": [test_id] if test_id else [],
            })
    return {
        key: item.get(key)
        for key in (
            "id", "title", "severity", "narrative", "management_response",
            "rcm_refs", "rcm_semantic_refs", "test_refs", "execution_refs",
            "cause_pending", "auditor_confirmed", "confirmed_by_kind", "source",
        )
    } | {
        "evidence": [
            {
                "id": ref.get("id"), "source_kind": ref.get("source_kind"),
                "source_id": ref.get("source_id"), "source_sha1": ref.get("source_sha1"),
                "page": ref.get("page"), "field": ref.get("field"),
            }
            for ref in item.get("evidence_refs") or []
        ],
        "consolidation": (
            {
                "role": consolidation.get("role"),
                "relation": consolidation.get("relation"),
                "group_id": consolidation.get("group_id"),
                "members": list(consolidation.get("members") or []),
                "into": consolidation.get("into"),
            }
            if consolidation
            else None
        ),
        "supporting_procedures": supporting,
    }


def _apm_context(markdown: str) -> dict:
    """Narrow fallback for older workspaces whose APM predates context storage."""
    labels = {
        "objective": "objective", "entity": "entity", "period": "period",
        "scope": "scope", "materiality": "materiality",
        "objective & scope": "objective_scope",
    }
    recovered = {}
    pattern = re.compile(r"^\s*[-*]?\s*(?:\*\*)?([^:*]+?)(?:\*\*)?\s*:\s*(.+?)\s*$")
    for line in str(markdown or "").splitlines():
        match = pattern.match(line)
        if not match:
            continue
        key = labels.get(re.sub(r"\s+", " ", match.group(1).strip().casefold()))
        value = match.group(2).strip()
        if not key or not value:
            continue
        if key == "objective_scope":
            recovered.setdefault("objective", value)
            recovered.setdefault("scope", value)
        else:
            recovered.setdefault(key, value)
    return recovered


def _planning_context(workspace: Workspace) -> dict:
    structured = dict(workspace.planning.get("context") or {})
    fallback = _apm_context(apm_analytics.for_model(str(workspace.planning.get("apm_markdown") or "")))
    return {
        key: structured.get(key) or fallback.get(key)
        for key in _PLANNING_FIELDS
    }


def _apm_section(workspace: Workspace, *needles: str) -> str:
    """The first APM section whose heading matches one of ``needles``.

    The APM already holds the engagement's background in the auditor's own
    prose, so the report takes it from there rather than re-deriving it from the
    control matrix. A firm that renames the heading loses the passage rather
    than getting the wrong one; objective and scope still come from the
    structured planning context either way.
    """
    bodies = templates_store.section_bodies(
        apm_analytics.for_model(str(workspace.planning.get("apm_markdown") or ""))
    )
    for needle in needles:
        for key, body in bodies.items():
            if needle in key and body.strip():
                return body.strip()
    return ""


def _narrative_section(item: dict, *needles: str) -> str:
    """One section of a finding's narrative, matched loosely by heading."""
    bodies = templates_store.section_bodies(str(item.get("narrative") or ""))
    for needle in needles:
        for key, body in bodies.items():
            if needle in key and body.strip():
                return body.strip()
    return ""


def _comparable_title(item: dict) -> str:
    """One finding's title reduced to what a duplicate check should compare."""
    return " ".join(str(item.get("title") or "").casefold().split())


def _ordered_findings(items: list[dict]) -> list[dict]:
    """Confirmed findings, most severe first, ties broken by id."""
    return sorted(
        items,
        key=lambda item: (
            _SEVERITY_RANK.get(str(item.get("severity") or "").casefold(), 9),
            str(item.get("id") or ""),
        ),
    )


def _result_states(context: dict) -> list[str]:
    """Each criterion's result state: from ``criteria`` (the interface's
    items), or — for a caller holding only roll-up rows — each row's
    ``control_conclusion`` read through the RCM's mapping."""
    if "criteria" in context:
        return [
            str((entry.get("result") or {}).get("state") or "no_conclusion")
            for entry in context["criteria"] or []
        ]
    return [
        criteria.RCM_STATES.get(value or "no_conclusion", value)
        for value in (
            str(row.get("control_conclusion") or "").casefold()
            for row in context.get("rcm") or []
        )
    ]


def rating_band(context: dict) -> dict:
    """The engagement ratings the recorded evidence permits.

    The draft chooses the rating; it never chooses the band. Confirmed finding
    severities, ineffective controls, and rows the fieldwork could not conclude
    on each set a ceiling, and open fieldwork withholds a rating entirely. An
    overstated rating is the one claim in this report a reader cannot check
    against the evidence themselves, so the ceiling is computed here and
    enforced by :func:`quality_checks` against whatever the draft finally says.

    Only optimism is constrained. An auditor who judges the environment worse
    than the ceiling is exercising judgment the evidence does not contradict.
    """
    findings = context.get("findings") or []
    if context.get("preliminary"):
        return {
            "assignable": False,
            "ceiling": None,
            "allowed": [],
            # A reason completes "no rating because …" and "no rating while …",
            # so it names the cause and stops there.
            "reasons": ["fieldwork, evidence, or auditor judgment remains open"],
        }
    severities = {str(item.get("severity") or "").casefold() for item in findings}
    states = _result_states(context)
    rows = states
    ineffective = sum(value == "not_met" for value in states)
    unconcluded = sum(value == "no_conclusion" for value in states)
    constraints: list[tuple[int, str]] = []
    if "critical" in severities:
        constraints.append((2, "a confirmed critical-severity finding was recorded"))
    if "high" in severities:
        constraints.append((1, "a confirmed high-severity finding was recorded"))
    if ineffective:
        constraints.append((1, f"{counted(ineffective, 'control')} {verb(ineffective, 'was', 'were')} concluded ineffective"))
    if rows and ineffective >= max(1, len(rows) // 3):
        constraints.append((
            2, f"{ineffective} of {len(rows)} controls were concluded ineffective"
        ))
    if rows and unconcluded >= max(1, len(rows) // 3):
        constraints.append((
            1, f"{unconcluded} of {len(rows)} controls reached no conclusion"
        ))
    if rows and unconcluded >= max(1, len(rows) // 2):
        constraints.append((
            2, f"{unconcluded} of {len(rows)} controls reached no conclusion"
        ))
    ceiling = max((index for index, _reason in constraints), default=0)
    return {
        "assignable": True,
        "ceiling": RATINGS[ceiling],
        "allowed": list(RATINGS[ceiling:]),
        "reasons": list(dict.fromkeys(reason for _index, reason in constraints)),
    }


def _incomplete_coverage(
    workspace: Workspace,
    workflow: dict | None = None,
    *,
    completion: dict | None = None,
) -> dict:
    """Summarize coverage lost before deterministic report generation.

    Workspace gaps remain authoritative after a partial workflow commits its
    successful branches.  Workflow unit failures add the otherwise-transient
    reason that those gaps remain, without turning report generation itself
    into a completion gate.
    """
    stages = (workflow or {}).get("stages") or []
    failed_statuses = {"failed", "conflict"}
    failed_planning = sum(
        unit.get("status") in failed_statuses
        for stage in stages
        if str(stage.get("capability") or "").startswith("planning.")
        for unit in stage.get("units") or []
    )
    failed_definitions = sum(
        unit.get("status") in failed_statuses
        for stage in stages
        if stage.get("capability") == "tests.specified"
        for unit in stage.get("units") or []
    )
    if completion is None:
        completion = rcm_execution.completion(workspace)
    coverage = completion.get("coverage") or {}
    # Counted apart from the artifacts that do not exist. A control with no
    # procedure was not tested, which a reader must be able to tell from a
    # control that was tested and found clean; both render as an absence in a
    # findings list, and only one of them is assurance.
    untested_controls = len(coverage.get("rows_without_tests") or [])
    missing_planning = (
        int(not str(workspace.planning.get("apm_markdown") or "").strip())
        + int(not workspace.rcm)
    )
    missing_definitions = len(coverage.get("unspecified_tests") or [])
    return {
        "failed_planning_units": failed_planning,
        "missing_planning_items": missing_planning,
        "untested_controls": untested_controls,
        "capped_conclusions": [
            str(item.get("reason") or "")
            for item in completion.get("evidence_ceilings") or []
        ],
        "failed_execution_definition_units": failed_definitions,
        "missing_execution_definitions": missing_definitions,
        # The same distinction one level out from ``untested_controls``. That
        # counts controls the matrix wrote and no procedure covered; this
        # counts columns of the supplied populations that no procedure names at
        # all — a gap no matrix row has to exist for anyone to have.
        "untested_columns": column_coverage.untested_column_warning(
            completion.get("untested_columns") or []
        ),
        "undispositioned_analyses": int(
            completion.get("undispositioned_analyses") or 0
        ),
        "declined_analyses": int(completion.get("declined_analyses") or 0),
    }


def _coverage_warnings(coverage: dict) -> list[str]:
    warnings = []
    failed_planning = int(coverage.get("failed_planning_units") or 0)
    missing_planning = int(coverage.get("missing_planning_items") or 0)
    if failed_planning or missing_planning:
        warnings.append(
            "Incomplete planning coverage: "
            f"{counted(failed_planning, 'planning step')} failed and "
            f"{counted(missing_planning, 'required planning item')} {verb(missing_planning, 'is', 'are')} missing."
        )
    untested = int(coverage.get("untested_controls") or 0)
    if untested:
        warnings.append(
            f"{counted(untested, 'control')} in the matrix {verb(untested, 'was', 'were')} "
            "not tested: no procedure was performed over them, which is not the "
            "same as a procedure that found no exception."
        )
    capped = list(coverage.get("capped_conclusions") or [])
    if capped:
        warnings.append(
            f"{counted(len(capped), 'control conclusion')} "
            f"{verb(len(capped), 'was', 'were')} limited by the evidence obtained "
            f"rather than by what the tests found: {' '.join(dict.fromkeys(capped))}"
        )
    failed_definitions = int(coverage.get("failed_execution_definition_units") or 0)
    missing_definitions = int(coverage.get("missing_execution_definitions") or 0)
    if failed_definitions or missing_definitions:
        warnings.append(
            "Incomplete execution-definition coverage: "
            f"{counted(failed_definitions, 'execution-definition step')} failed and "
            f"{counted(missing_definitions, 'required execution definition')} {verb(missing_definitions, 'is', 'are')} missing."
        )
    columns = str(coverage.get("untested_columns") or "").strip()
    if columns:
        warnings.append(columns)
    declined = int(coverage.get("declined_analyses") or 0)
    if declined:
        warnings.append(
            f"{counted(declined, 'exploratory procedure')} that flagged records "
            f"{verb(declined, 'was', 'were')} reviewed and judged not to evidence "
            "a control failure; each carries a recorded reason."
        )
    pending = int(coverage.get("undispositioned_analyses") or 0)
    if pending:
        warnings.append(
            f"{counted(pending, 'exploratory procedure')} flagged records and "
            f"{verb(pending, 'was', 'were')} neither tested nor dispositioned."
        )
    return warnings


def _report_test_projection(workspace: Workspace, test: dict) -> dict:
    """Project what one test *found*, without how it was performed.

    A report states what was tested and what came of it. The procedure itself —
    step instructions, questions, document ids — is working-paper material, and
    reproducing it here was the single largest part of the drafting payload
    while contributing nothing a reader of the report can use. Hashes go for the
    same reason: provenance travels on the finding's evidence anchors and in the
    activity ledger, not through a drafting prompt. Recorded limitations are
    collected once at the top level rather than repeated under every test.
    """

    projection = {
        key: test.get(key)
        for key in (
            "id",
            "title",
            "objective",
            "criteria",
            "status",
            "result_summary",
            "conclusion",
            "exception_count",
            "open_exception_count",
            "finding_refs",
        )
    }
    if doc_tests.is_cycle_test(test):
        # A cycle test's item counts live only in its roll-up, and they are what
        # its control conclusion rests on.
        rollup = doc_tests.result_rollup(test)
        projection["rollup"] = rollup
        projection["control_conclusion"] = rollup["control_conclusion"]
    else:
        projection["control_conclusion"] = test.get("control_conclusion")
    if "engine" in test and test.get("last_run"):
        # A Data Test's durable result carries the one thing its definition does
        # not: whether the comparison it ran was semantically capable of finding
        # anything. A clean result from an impossible comparison is not evidence,
        # and a conclusion drawn over it would be unsupported.
        result = data_tests.load_result(workspace, test["id"], test["last_run"]["id"])
        projection["latest_result"] = {
            key: result.get(key)
            for key in (
                "status", "verdict", "verdict_text", "exception_count",
                "semantic_valid", "semantic_issues",
            )
        }
    return projection


def build_context(
    workspace: Workspace, *, workflow: dict | None = None, persist_rollup: bool = False
) -> dict:
    """Build report context without structured rows or document excerpts.

    This is the engagement's reporting state, and it is deliberately one view of
    each fact. The same test previously appeared under its RCM row, again in the
    roll-up, and again in the document-test list; the report needs it once. What
    remains is what a reader of the report could be told: the planning basis,
    the matrix and what each control concluded, what each test found, the
    confirmed findings, and the limitations bounding all of it.

    The pass resolves the same Document Test scope once per confirmed finding —
    ``support_issues`` asks for the set of known test IDs, which lists and
    hydrates every test, and cycle-vouching tests re-validate every evidence
    record on each hydration.  Nothing here writes a test, so the whole pass
    runs inside the memoization scope ``doc_tests`` already provides for this
    fan-out, as ``quality_checks`` does for the identical reason.
    """
    with doc_tests.request_cache_scope():
        return _build_context(
            workspace, rcm_execution.document_test_index(workspace),
            workflow=workflow, persist_rollup=persist_rollup,
        )


def _build_context(
    workspace: Workspace, document_tests: rcm_execution.DocumentTestIndex,
    *, workflow: dict | None = None, persist_rollup: bool = False,
) -> dict:
    rolled = rcm_execution.rollup(workspace, persist=persist_rollup, document_tests=document_tests)
    completion = rcm_execution.completion_from_rollup(workspace, document_tests, rolled)
    totals = {
        "items": 0,
        "tested_items": 0,
        "failed_items": 0,
        "incomplete_items": 0,
        "assertion_mismatches": 0,
        "exceptions": 0,
        "manual_review": 0,
        "pending": 0,
    }
    for test in document_tests.tests:
        rollup = doc_tests.result_rollup(test)
        for key in totals:
            totals[key] += int(rollup.get(key) or 0)
    context = _planning_context(workspace)
    linked_data_tests = [item for item in workspace.data_tests if item.get("rcm_id")]
    # An absorbed finding is reported under its lead as a supporting procedure
    # and never as a row of its own: it left the report, not the workspace.
    supported = [
        item for item in workspace.findings
        if item.get("auditor_confirmed")
        and not finding_consolidation.is_absorbed(item)
        and not support_issues(workspace, item)
    ]
    risk_distribution = {
        rating: sum(
            str(item.get("risk_rating") or "").casefold() == rating
            for item in workspace.rcm
        )
        for rating in ("critical", "high", "medium", "low")
    }
    incomplete_coverage = _incomplete_coverage(
        workspace, workflow, completion=completion,
    )
    rolled_by_rcm = {item["rcm_id"]: item for item in rolled["rows"]}
    # Read after the roll-up, so each item's result is the one just computed.
    in_scope = _Criteria(workspace, document_tests)
    rcm_items = {item.id: item for item in in_scope.of_kind("rcm")}
    coverage = _coverage(workspace, in_scope)
    return {
        "workspace": {"id": workspace.id, "name": workspace.name, "description": workspace.description},
        "planning": {
            "objective": context.get("objective"), "entity": context.get("entity"),
            "period": context.get("period"), "scope": context.get("scope"),
            "materiality": context.get("materiality"),
        },
        "rcm": [
            {
                "id": item.get("id"), "process": item.get("process"),
                "risk": item.get("risk"), "risk_rating": item.get("risk_rating"),
                "business_cycle": item.get("business_cycle"),
                "control": item.get("control"),
                "control_conclusion": (rolled_by_rcm.get(item["id"]) or {}).get("control_conclusion"),
                "assurance_scopes": (rolled_by_rcm.get(item["id"]) or {}).get("assurance_scopes") or [],
                "review_status": item.get("review_status"),
                "tests": [
                    _report_test_projection(workspace, test)
                    for test in in_scope.tests(rcm_items[str(item["id"])])
                ],
            }
            for item in workspace.rcm
        ],
        # Every criterion in scope through the one interface (framework 4c):
        # the rating band and the findings' grouping read these, not the rows.
        "criteria": [
            {**item.as_dict(), "procedures": list(item.procedure_refs)}
            for item in in_scope.items
        ],
        "findings": [_safe_finding(item, workspace) for item in supported],
        "draft_findings_excluded": [
            item["id"] for item in workspace.findings
            if item not in supported and not finding_consolidation.is_absorbed(item)
        ],
        "absorbed_findings": [
            {"id": item["id"], "into": (item.get("consolidation") or {}).get("into")}
            for item in workspace.findings
            if finding_consolidation.is_absorbed(item)
        ],
        "scope_limitations": [
            {
                "rcm_id": item.id if item.kind == "rcm" else None,
                "criterion_ref": item.ref,
                "test_id": test["id"],
                "text": test.get("scope_limitations"),
            }
            for item in in_scope.items
            for test in in_scope.tests(item)
            if str(test.get("scope_limitations") or "").strip()
        ],
        "completion": completion,
        "preliminary": completion["status"] != "completed",
        "incomplete_coverage": incomplete_coverage,
        "coverage": coverage,
        "statistics": {
            "rcm_rows": len(workspace.rcm),
            "risk_distribution": risk_distribution,
            "tests": sum(len(in_scope.tests(item)) for item in in_scope.items),
            "data_tests": len(linked_data_tests), "findings": len(supported),
            "criteria": coverage["criteria"],
            "criteria_concluded": coverage["concluded"],
            "requirements": coverage["requirements"],
            "requirements_answered": coverage["requirements_answered"],
            "requirements_assessed_for_design": coverage["requirements_assessed_for_design"],
            "risks_without_control": coverage["risks_without_control"],
            "draft_findings": len(workspace.findings) - len(supported),
            "document_tests": len(document_tests.tests), **totals,
        },
    }


def _answer_empty_sections(markdown: str, *, cause_pending: bool) -> str:
    """Give an unanswered narrative heading a statement, not a blank space.

    An auditor may formally defer the cause when the evidence does not establish
    it, which is the honest answer — but the report has to say so. Rendering the
    heading with nothing beneath it reads as an omission, and repeated once per
    finding it reads as a broken document.
    """
    # Horizontal whitespace only: a ``\s*$`` tail would consume the blank line
    # after the heading, and the replacement text would land in the wrong place.
    matches = list(re.finditer(r"^(#{1,6})[ \t]+(.+?)[ \t]*$", markdown, re.MULTILINE))
    parts: list[str] = []
    cursor = 0
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(markdown)
        body = markdown[match.end():end]
        parts.append(markdown[cursor:match.end()])
        if not body.strip():
            deferred = (
                cause_pending
                and templates_store.section_key(match.group(2)) in CAUSE_SECTION_KEYS
            )
            parts.append(
                "\n\n"
                + (
                    "Not established by the evidence obtained; pending auditor "
                    "follow-up."
                    if deferred
                    else "Not stated."
                )
            )
        parts.append(body)
        cursor = end
    parts.append(markdown[cursor:])
    return "".join(parts)


def _finding_narrative(item: dict) -> str:
    """One finding's narrative, placed under its report heading unchanged.

    The narrative is authored as final report prose, so it is copied rather than
    reformatted. Only its heading depth moves: a finding sits at ``###`` in the
    report, so the narrative's own ``##`` sections are demoted to ``####`` to
    keep the document's outline intact. Authoring comments never travel.
    """
    body = templates_store.strip_guidance(item.get("narrative") or "").strip()
    if not body:
        return "The finding narrative has not been completed."
    return _answer_empty_sections(
        re.sub(
            r"^(#{1,4})(?=\s)",
            lambda match: "#" * min(len(match.group(1)) + 2, 6),
            body,
            flags=re.MULTILINE,
        ),
        cause_pending=bool(item.get("cause_pending")),
    )


def _finding_href(workspace_id: str, finding_id: str) -> str:
    """The in-app route that opens one finding.

    Findings live on their own path (``/workspace/<id>/findings``) and the
    finding they open is the ``finding`` query key that surface owns. The link
    is absolute because the report is read from its own path: a query-only href
    resolves against whatever page the reader is on and lands nowhere.
    """
    return (
        f"/workspace/{quote(str(workspace_id), safe='')}"
        f"/findings?finding={quote(str(finding_id), safe='')}"
    )


def _finding_link(workspace_id: str, item: dict) -> str:
    return f"[Finding {item['id']}]({_finding_href(workspace_id, item['id'])})"


# The report route once carried its destination in a ``?tab=`` query, and that
# form survives in every report generated before findings moved onto their own
# path. Both spellings name the same finding, so citation matching keys on the
# ``finding`` query key rather than on the route that precedes it.
_FINDING_QUERY = re.compile(r"[?&]finding=([A-Za-z0-9_-]+)")
_LEGACY_FINDING_LINK = re.compile(r"\(\?tab=findings\\?&finding=([A-Za-z0-9_-]+)\)")


def _finding_citations(markdown: str) -> set[str]:
    # Report text may have been edited by a Markdown editor, which can escape
    # the ampersand in the canonical in-app URL.  Also accept any Markdown
    # link whose visible label is a finding ID: the destination may be an
    # in-report anchor (``#f-...``), an app route (``finding:F-...``), or the
    # canonical query route.  Citation status is based on the visible finding
    # reference, not on the link target.
    # Treat the Markdown escape as equivalent to a literal ampersand for
    # citation matching; it is presentation syntax, not a different route.
    searchable = str(markdown).replace(r"\&", "&")
    citations = {match.group(1) for match in _FINDING_QUERY.finditer(searchable)}
    citations.update(
        match.group(1)
        for match in re.finditer(
            r"\[\s*(?:Finding\s+)?(F-[A-Za-z0-9_-]+)\s*\](?:\s*\([^)]*\))?",
            searchable,
        )
    )
    # Older report templates prepended ``F-`` to an ID that already carried
    # that prefix. Retain those links as citations while normalizing only the
    # repeated prefix; an ordinary finding ID remains unchanged.
    normalized = set(citations)
    for citation in citations:
        current = citation
        while current.startswith("F-F-"):
            current = current[2:]
            normalized.add(current)
    return normalized


def _normalize_finding_citations(workspace: Workspace, markdown: str) -> str:
    normalized = str(markdown)
    for finding in workspace.findings:
        finding_id = str(finding["id"])
        pattern = re.compile(rf"\[\s*(?:Finding\s+)?{re.escape(finding_id)}\s*\](?!\s*\()")
        normalized = pattern.sub(_finding_link(workspace.id, finding), normalized)
    return normalized


def _upgrade_legacy_finding_links(workspace_id: str, markdown: str) -> str:
    """Point a stored report's ``?tab=`` finding links at the route they name.

    Reports are long-lived documents that outlive the URL shape they were
    written against, and an auditor-edited one is not regenerated just because
    the route moved. Rewriting the destination on read keeps those links live
    without touching the prose around them; the next save persists it.
    """
    return _LEGACY_FINDING_LINK.sub(
        lambda match: f"({_finding_href(workspace_id, match.group(1))})", str(markdown)
    )


def _ensure_preliminary_label(markdown: str, preliminary: bool) -> str:
    if not preliminary:
        return markdown
    body = re.sub(
        r"^#\s+.*$", "# Preliminary Internal Audit Working Draft",
        str(markdown or "").strip(), count=1, flags=re.MULTILINE,
    )
    banner = (
        "> **Preliminary working draft:** fieldwork, evidence, review, or auditor "
        "judgment remains open. This document is not a final audit opinion."
    )
    if "preliminary working draft" not in body.casefold():
        first_break = body.find("\n")
        if first_break < 0:
            body = body + "\n\n" + banner
        else:
            body = body[:first_break] + "\n\n" + banner + body[first_break:]
    return body.strip() + "\n"


def _report_title(workspace: Workspace, context: dict, template: str) -> str:
    """The template's title line with its planning placeholders filled."""
    planning = context["planning"]
    replacements = {
        "workspace": workspace.name,
        "entity": planning.get("entity") or "Not stated",
        "period": planning.get("period") or "Not stated",
        "objective": planning.get("objective") or "Not stated",
        "scope": planning.get("scope") or "Not stated",
        "materiality": planning.get("materiality") or "Not stated",
    }
    title = next(
        (line.strip() for line in template.splitlines() if line.startswith("# ")),
        "# Internal Audit Report",
    )
    for key, value in replacements.items():
        title = title.replace(f"{{{{{key}}}}}", str(value))
    return title


def _part_label(index: int) -> str:
    """The letter one top-level part is numbered with: A, B, ... Z, AA."""
    label = ""
    while True:
        index, remainder = divmod(index, 26)
        label = chr(ord("A") + remainder) + label
        if index == 0:
            return label
        index -= 1


def _finding_numbers(context: dict) -> dict[str, int]:
    """Each confirmed finding's number in the report, from its detail order.

    One numbering serves both places a finding appears, so an executive table
    row names the finding a reader then turns to rather than leaving them to
    match on title.
    """
    return {
        str(item.get("id")): index + 1
        for index, item in enumerate(_ordered_findings(context.get("findings") or []))
    }


def _assemble(workspace: Workspace, context: dict, sections: dict[str, str]) -> str:
    """Render the configured sections into the report's two-level structure.

    The template declares one flat list of sections; the document has two
    levels. Everything before the detail section is a sub-part of the executive
    summary and renders one level down under an inserted grouping heading, so a
    firm reorders or renames those sub-parts without restating the nesting.
    """
    template = templates_store.get_template(workspace, "report")["markdown"]
    headings = templates_store.sections(template) or list(_DEFAULT_HEADINGS)
    detail_index = next(
        (
            index
            for index, heading in enumerate(headings)
            if templates_store.section_key(heading) == _DETAIL_SECTION_KEY
        ),
        len(headings),
    )
    lines = [_report_title(workspace, context, template), ""]
    part = 0
    for index, heading in enumerate(headings):
        if index == 0 and detail_index:
            lines.extend([f"## {_part_label(part)}. {EXECUTIVE_SUMMARY_HEADING}", ""])
            part += 1
        body = str(sections.get(templates_store.section_key(heading)) or "").strip()
        if index < detail_index:
            label = f"### {index + 1}. {heading}"
        else:
            label = f"## {_part_label(part)}. {heading}"
            part += 1
        lines.extend(
            [
                label,
                "",
                body or _UNWRITTEN_SECTION,
                "",
            ]
        )
    return "\n".join(lines).strip() + "\n"


def _table_cell(value: object) -> str:
    """One table cell: single-line, with the column separator neutralized."""
    return " ".join(str(value or "").split()).replace("|", "\\|") or "Not stated"


def _first_sentence(value: str) -> str:
    text = " ".join(str(value or "").split())
    match = re.match(r"(.+?[.!?])(?:\s|$)", text)
    return (match.group(1) if match else text).strip()


def _limitation_texts(context: dict) -> list[str]:
    """Every recorded limitation once, in a stable order."""
    texts = list(
        dict.fromkeys(
            str(item.get("text") or "").strip()
            for item in context.get("scope_limitations") or []
            if str(item.get("text") or "").strip()
        )
    )
    texts.extend(_design_only_limitation(context.get("coverage")))
    if context.get("preliminary"):
        texts.extend(_coverage_warnings(context.get("incomplete_coverage") or {}))
    return texts


def _finding_processes(context: dict, item: dict) -> str:
    """The group name(s) — an RCM row's process — one finding sits under."""
    refs = set(criteria.finding_refs(item))
    # A regenerated matrix keeps a row's semantic id while changing its id, so
    # the semantic refs are what still name the process once the id is gone.
    semantic = {str(value) for value in item.get("rcm_semantic_refs") or []}
    names = {
        str(entry.get("group") or "").strip()
        for entry in context.get("criteria") or []
        if str(entry.get("ref")) in refs
        or (entry.get("semantic_id") and str(entry["semantic_id"]) in semantic)
    }
    return "; ".join(sorted(value for value in names if value))


def _key_findings(context: dict) -> list[dict]:
    """The findings the executive table carries, most severe first."""
    return [
        item
        for item in _ordered_findings(context.get("findings") or [])
        if str(item.get("severity") or "").casefold() in KEY_FINDING_SEVERITIES
    ]


def _grouped_by_process(context: dict, items: list[dict]) -> list[dict]:
    """Findings ordered so that those sharing a process sit together.

    Groups lead with their most severe finding, and the severest group leads the
    table, so grouping never buries a critical finding behind a quieter process.
    """
    groups: dict[str, list[dict]] = {}
    for item in items:
        groups.setdefault(_finding_processes(context, item), []).append(item)
    return [
        item
        for _rank, _process, group in sorted(
            (
                (
                    min(
                        _SEVERITY_RANK.get(
                            str(entry.get("severity") or "").casefold(), 9
                        )
                        for entry in group
                    ),
                    process,
                    group,
                )
                for process, group in groups.items()
            ),
            key=lambda entry: entry[:2],
        )
        for item in group
    ]


def _key_findings_table(context: dict, drafted: list[dict] | None = None) -> str:
    """The executive table: drafted prose fills two cells, records fill the rest.

    Process and risk level are already recorded facts, so they are never taken
    from a response — only the two cells that genuinely require compression are.
    """
    items = _key_findings(context)
    if not items:
        return "No high-risk findings were identified."
    cells = {
        str(row.get("finding_id")): row
        for row in drafted or []
        if isinstance(row, dict)
    }
    numbers = _finding_numbers(context)
    lines = [
        "| # | Process | Key Finding | Risk Level | Recommendation |",
        "| --- | --- | --- | --- | --- |",
    ]
    seen_processes: set[str] = set()
    for item in _grouped_by_process(context, items):
        row = cells.get(str(item.get("id"))) or {}
        process = _finding_processes(context, item)
        # Markdown has no row spanning, so a process is named once and its
        # remaining findings continue under a blank cell — which is what a
        # merged cell looks like in a rendered table.
        label = "" if process in seen_processes else process
        seen_processes.add(process)
        lines.append(
            "| "
            + " | ".join(
                (
                    _table_cell(numbers.get(str(item.get("id")), "")),
                    _table_cell(label) if label else " ",
                    _table_cell(
                        row.get("key_finding")
                        or _first_sentence(_narrative_section(item, "condition"))
                        or item.get("title")
                    ),
                    _table_cell(str(item.get("severity") or "").title()),
                    _table_cell(
                        row.get("recommendation")
                        or _first_sentence(
                            _narrative_section(item, "recommendation", "remedy")
                        )
                    ),
                )
            )
            + " |"
        )
    return "\n".join(lines)


def _summary_of_findings(workspace: Workspace, context: dict) -> str:
    """The confirmed findings counted by severity for the audited unit.

    Assembled, never drafted: this is arithmetic over the same findings the
    detail section carries, and a count a model produced would be one more
    number the report's own checks would have to police.
    """
    items = context.get("findings") or []
    if not items:
        return "No auditor-confirmed, evidence-supported findings have been recorded."
    counts = {
        severity: sum(
            str(item.get("severity") or "").casefold() == severity for item in items
        )
        for severity in _SUMMARY_SEVERITIES
    }
    uncounted = len(items) - sum(counts.values())
    lines = [
        "| Unit | " + " | ".join(name.title() for name in _SUMMARY_SEVERITIES) + " |",
        "| --- | " + " | ".join("---" for _ in _SUMMARY_SEVERITIES) + " |",
        f"| {_table_cell(workspace.name)} | "
        + " | ".join(str(counts[name]) for name in _SUMMARY_SEVERITIES)
        + " |",
    ]
    if uncounted:
        # The table's columns are the severities a finding is reported at; an
        # informational finding is still recorded, so it is stated rather than
        # quietly dropped from a count the reader will treat as complete.
        lines.extend([
            "",
            f"A further {counted(uncounted, 'finding')} {verb(uncounted, 'is', 'are')} recorded at informational "
            "severity and are not counted above.",
        ])
    return "\n".join(lines)


def _detailed_findings(context: dict) -> str:
    """Every confirmed finding in full, most severe first.

    Assembled, never drafted: the narrative is auditor-approved report prose and
    the management response belongs with the finding it answers, not in a
    separate list a reader has to cross-reference.
    """
    items = _ordered_findings(context.get("findings") or [])
    if not items:
        return "No auditor-confirmed, evidence-supported findings have been recorded."
    numbers = _finding_numbers(context)
    # Where no response has been received at all, that is one fact about the
    # engagement rather than a line to repeat under every finding.
    any_response = any(
        str(item.get("management_response") or "").strip() for item in items
    )
    blocks = []
    for item in items:
        response = str(item.get("management_response") or "").strip()
        parts = [
            f"### {numbers[str(item['id'])]}. {item.get('title') or item['id']}",
            f"**Severity:** {str(item.get('severity') or 'medium').title()} · "
            f"**Reference:** {_finding_link(context['workspace']['id'], item)}",
        ]
        if item.get("confirmed_by_kind") == "agent":
            # Confirmed on an auto-mode run's authority, not a reviewer's. The
            # report says so beside the finding it applies to, so a reader
            # never takes a delegated confirmation for a reviewed one.
            parts.append(
                "**Confirmation:** confirmed by an auto-mode run; "
                "not yet reviewed by an auditor."
            )
        parts.append(_finding_narrative(item))
        supporting = list(item.get("supporting_procedures") or [])
        if supporting:
            # A consolidated finding names the procedures it absorbed, so the
            # reader can see each control that observed the issue without the
            # issue being reported once per control.
            parts.append(
                "**Supporting procedures:** the following procedures observed this issue "
                "and are reported in this finding.\n\n"
                + "\n".join(
                    f"- {member.get('title') or member.get('id')}"
                    + (
                        f" (tests {', '.join(member.get('test_refs') or [])})"
                        if member.get("test_refs")
                        else ""
                    )
                    for member in supporting
                )
            )
        if response:
            parts.append(f"**Management response:** {response}")
        blocks.append("\n\n".join(parts))
    if not any_response:
        blocks.insert(
            0, "No management responses have been received for the findings below."
        )
    return "\n\n".join(blocks)


def _introduction_body(workspace: Workspace, context: dict) -> str:
    planning = context["planning"]
    opening = (
        f"This report presents the results of the internal audit of "
        f"{workspace.name} at {planning.get('entity') or 'the entity'} for "
        f"{planning.get('period') or 'the period under review'}."
    )
    # The planning memorandum's citation markers are workbench navigation, not
    # report prose; the report's traceability travels on its evidence anchors.
    background = re.sub(
        r"\s*\[document:[^\]]*\]", "", _apm_section(workspace, "introduction", "background")
    )
    return "\n\n".join(part for part in (opening, background.strip()) if part)


def _scope_body(context: dict) -> str:
    planning = context["planning"]
    lines = [
        f"**Objective:** {planning.get('objective') or 'Not stated'}",
        "",
        f"**Scope:** {planning.get('scope') or 'Not stated'}",
    ]
    if str(planning.get("materiality") or "").strip():
        lines.extend(["", f"**Materiality:** {planning['materiality']}"])
    lines.extend(["", "**Scope limitations**", ""])
    texts = _limitation_texts(context)
    if not texts:
        lines.append("No scope limitations were recorded.")
        return "\n".join(lines)
    # Limitations are recorded per test, so an engagement with thin evidence
    # produces the same few gaps restated twenty times. Grouping them is the
    # drafting call's job; without it, the count is more use than the list.
    lines.extend(f"- {text}" for text in texts[:_SCOPE_LIMITATION_LIMIT])
    remaining = len(texts) - _SCOPE_LIMITATION_LIMIT
    if remaining > 0:
        lines.append(
            f"- A further {counted(remaining, 'limitation')} {verb(remaining, 'is', 'are')} recorded against "
            "individual tests and are set out in the working papers."
        )
    return "\n".join(lines)


def _recorded_work(stats: dict) -> str:
    """What fieldwork did, in the terms the engagement's criteria call for."""

    parts = []
    gaps = int(stats.get("risks_without_control") or 0)
    if stats.get("rcm_rows") or stats.get("tests") or not stats.get("requirements"):
        parts.append(
            f"{counted(stats['tests'], 'test')} over "
            f"{counted(stats['rcm_rows'] - gaps, 'control')}"
        )
    if gaps:
        parts.append(f"{counted(gaps, 'risk')} with no control identified")
    if stats.get("requirements"):
        answered = stats.get("requirements_answered") or 0
        assessed = stats.get("requirements_assessed_for_design") or 0
        if answered or not assessed:
            parts.append(
                f"answers to {answered} of {counted(stats['requirements'], 'requirement')}"
            )
        if assessed:
            parts.append(
                f"a design assessment of {assessed} of "
                f"{counted(stats['requirements'], 'requirement')} against the policies named"
            )
    return (
        f"Fieldwork recorded {counted(stats['findings'], 'confirmed finding')} across "
        + " and ".join(parts) + "."
    )


def _conclusion_body(context: dict, band: dict) -> str:
    stats = context["statistics"]
    recorded = _recorded_work(stats)
    if not band["assignable"]:
        return (
            "No overall rating is assigned because "
            + "; ".join(band["reasons"])
            + f". {recorded}"
        )
    lines = [
        f"**Rating: {str(band['ceiling']).title()}**",
        "",
        "This is the most favourable rating the recorded evidence permits and "
        f"requires auditor judgment to confirm or lower. {recorded}",
    ]
    if band["reasons"]:
        lines.extend(["", "It is bounded by: " + "; ".join(band["reasons"]) + "."])
    return "\n".join(lines)


def _deterministic_sections(
    workspace: Workspace, context: dict, band: dict
) -> dict[str, str]:
    """A body for every section, written from records alone."""
    return {
        _INTRODUCTION_SECTION_KEY: _introduction_body(workspace, context),
        _SCOPE_SECTION_KEY: _scope_body(context),
        _CONCLUSION_SECTION_KEY: _conclusion_body(context, band),
        _KEY_FINDINGS_SECTION_KEY: _key_findings_table(context),
        _SUMMARY_SECTION_KEY: _summary_of_findings(workspace, context),
        _DETAIL_SECTION_KEY: _detailed_findings(context),
    }


def deterministic_markdown(workspace: Workspace, context: dict | None = None) -> str:
    context = context or build_context(workspace)
    band = rating_band(context)
    rendered = _assemble(
        workspace, context, _deterministic_sections(workspace, context, band)
    )
    return _ensure_preliminary_label(rendered, bool(context.get("preliminary")))


#: A model turn as a run supplies it: system and user text in, content out.
#: An agent run passes its gateway's call so the report's turns are budgeted
#: and recorded with the run; without one, the transport is called directly.
ModelTurn = Callable[[str, str], str]

#: The model-written sections — introduction and scope, the conclusion, and the
#: key-findings table — one bounded turn each. A run sizes its budget by it.
DRAFTING_TURNS = 3


def _model_turn(
    workspace: Workspace, system: str, user: str, *, run_id: str | None = None,
    model: ModelTurn | None = None,
) -> str:
    if model is not None:
        content = str(model(system, user) or "").strip()
    else:
        stage = system.split("]", 1)[0].lstrip("[") if system.startswith("[") else "agent:report"
        with debug_store.trace_context(
            workspace_id=workspace.id, workspace_root=str(workspace.root), run_id=run_id, stage=stage,
            purpose="report_generation", artifact_refs=["report:draft"],
        ):
            message = llm.chat(
                [{"role": "system", "content": system}, {"role": "user", "content": user}],
                profile="agent",
            )
        content = str(message.get("content") or "").strip()
    if not content:
        raise llm.LLMError("The report model returned an empty response.")
    if content.startswith("```"):
        content = re.sub(r"^```(?:json|markdown)?\s*|\s*```$", "", content, flags=re.IGNORECASE)
    return content.strip()


# This call is the one that returns multi-paragraph prose with a bulleted list.
# Asking for that inside a JSON string invites an unescaped newline and loses
# the whole section to a parse error, so it returns Markdown under two known
# headings and the sections are split back out deterministically.
OVERVIEW_SYSTEM = (
    "[agent:report_overview]\n"
    "You draft the opening of an internal-audit report for auditor review. "
    "Return Markdown only, under exactly these two headings and no others:\n"
    "## Introduction\n"
    "## Objective and Scope\n"
    "Under `Introduction`, one short paragraph of three or four lines: who was "
    "audited, over what period, and what the process covers.\n"
    "Under `Objective and Scope`, two short paragraphs of three or four lines "
    "each — the objective, then the scope — stating the boundary of the work: "
    "what the audit covered and what it did not. Do not enumerate process areas, "
    "controls, or sub-processes; a list of everything in scope is an inventory, "
    "not a scope.\n"
    "Then a bolded `**Scope limitations**` line followed by at most five short "
    "bullets. The recorded limitations repeat the same few gaps in different "
    "words, so group them by what was missing — operating evidence, approval "
    "records, sourcing documentation, and so on — and say what each gap prevents "
    "the report from concluding. Reproducing the list is not a disclosure; a "
    "reader will not read twenty bullets. Disclose only what "
    "`scope_limitations` holds: a field the context leaves blank — the "
    "entity's name, the period, a methodology — is not a limitation of the "
    "work, and evidence the scope never called for is not missing. Where "
    "`scope_limitations` is empty, write the one bullet `No scope limitations "
    "were recorded.`\n"
    "`coverage` counts what the work concluded on: controls tested, and "
    "requirements answered by the auditor during fieldwork. An answered "
    "requirement is performed work with a result, and is coverage as a test "
    "is; do not report it as missing operating evidence. A requirement "
    "assessed against policies for design only was read in the policies, not "
    "tested in operation: report that work as a design assessment, and its "
    "operating effectiveness as not tested. A risk with no control identified "
    "is a gap in design found in the documents read, not a control tested.\n"
    "Use only the supplied context. Do not preview the conclusion, do not assign "
    "a rating, do not name tests or other workbench identifiers, and do not "
    "invent an authority, a period, or a criterion the context lacks."
)

CONCLUSION_SYSTEM = (
    "[agent:report_conclusion]\n"
    "You draft the audit conclusion of an internal-audit report, written for "
    "senior management. Return one JSON object only, with a string `rating` and "
    "a string `conclusion` holding Markdown body text with no heading of its "
    "own. `rating` must be one of `rating_band.allowed` — the set the recorded "
    "evidence permits — and a more favourable rating will be rejected; where "
    "`rating_band.assignable` is false, return an empty `rating` and assign "
    "none. Open the conclusion with the rating in bold. Evaluate the overall "
    "control environment: what the pattern across control conclusions and "
    "findings shows about how well the process is controlled, and where the "
    "weight of the risk sits. Do not recount the findings one by one. Disclose "
    "incomplete coverage. `requirements`, where supplied, are the "
    "requirements the auditor answered during fieldwork: conclusions on "
    "criteria, as control conclusions are. Those assessed against policies "
    "for design only conclude on whether the policies require what the "
    "requirement does — a gap there is a gap in design, not evidence that "
    "anything failed in operation. A control conclusion of `no_control` is a "
    "risk with no control identified: a gap in the design of the control "
    "environment, where any test on it looked for the risk itself.\n"
    "Any figure you state must match `statistics` exactly — but state only the "
    "few that carry the conclusion. Reciting the set is not a conclusion, and a "
    "senior reader will not read past it.\n"
    "Write in audit language, never in the language of the tool: no test counts, "
    "no test identifiers, and no mention of data tests, document tests, items, "
    "roll-ups, manual reviews, assertion mismatches, or exception records. "
    "Three to five sentences, no hedging."
)

KEY_FINDINGS_SYSTEM = (
    "[agent:report_key_findings]\n"
    "You compress audit findings into an executive table. Return one JSON "
    "object only, with a `rows` array holding one object per supplied finding: "
    "string `finding_id`, string `key_finding`, and string `recommendation`.\n"
    "`key_finding` is one short sentence stating the scale of the issue and the "
    "control that failed — how many cases, and their total value where the "
    "narrative gives amounts. Aggregate: this reader is deciding where to direct "
    "attention, not reviewing transactions.\n"
    "    Write: \"1 case totalling 99.3 million where the approver's delegated "
    "financial authority was exceeded.\"\n"
    "    Not:   \"REQ2024081 for 99,348,150 was approved by approver 1002, whose "
    "delegated limit was 10,000,000.\"\n"
    "Never name an individual record, person, staff number, document, file, or "
    "system field, and never mention tests, exceptions recorded or withheld, "
    "result validity, or any other mechanic of how the work was performed.\n"
    "`recommendation` is one short imperative sentence: the action management "
    "should take, with no record identifiers.\n"
    "Never introduce a fact the narrative does not carry, never omit a supplied "
    "finding, and keep every cell on one line.\n"
    "Use British spelling — analyse, summarise, recognise, organisation."
)


def _model_json(
    workspace: Workspace, system: str, payload: dict, *, run_id: str | None = None,
    model: ModelTurn | None = None,
) -> dict:
    """One contracted model turn whose response must be a JSON object."""
    parsed = json.loads(
        _model_turn(
            workspace,
            system,
            json.dumps(payload, ensure_ascii=False, default=str),
            run_id=run_id,
            model=model,
        )
    )
    if not isinstance(parsed, dict):
        raise TypeError("the report model returned a non-object response")
    return parsed


def _overview_coverage(context: dict) -> dict:
    """The work's coverage as the opening reads it, in the engagement's terms.

    A kind of work the engagement did not do is left out rather than counted
    as zero: told a checklist audit had "0 controls, 0 tests", the opening
    wrote that no controls were tested and that answering the checklist "does
    not constitute control testing".
    """

    coverage = context["coverage"]
    stats = context["statistics"]
    gaps = int(coverage.get("risks_without_control") or 0)
    counts = {
        "controls": stats["rcm_rows"] - gaps,
        "risks_with_no_control_identified": gaps,
        "tests": stats["tests"],
        "requirements": coverage["requirements"],
        "requirements_answered_during_fieldwork": coverage["requirements_answered"],
        "requirements_assessed_against_policies_for_design_only": coverage[
            "requirements_assessed_for_design"
        ],
    }
    kept = {
        key: value for key, value in counts.items()
        if value or (key in ("controls", "tests") and not coverage["requirements"])
    }
    return {**kept, "criteria_concluded": coverage["concluded"], "criteria": coverage["criteria"]}


def _overview_call_context(workspace: Workspace, context: dict) -> dict:
    """What the introduction and scope call may use.

    The objective and scope are the auditor's own, taken from the planning
    basis; the control matrix is not offered, because the reader needs the
    boundary of the work rather than its inventory.
    """
    return {
        "engagement": workspace.name,
        "planning": context["planning"],
        "background_from_planning_memorandum": _apm_section(
            workspace, "introduction", "background"
        ),
        # Counts only. Handing over the process names produced a scope paragraph
        # that listed all nineteen of them: an inventory, not a boundary.
        "coverage": _overview_coverage(context),
        "scope_limitations": _limitation_texts(context),
        "preliminary": context["preliminary"],
    }


def _conclusion_call_context(context: dict, band: dict) -> dict:
    """What the audit-conclusion call may use.

    A conclusion about the control environment is drawn from what the controls
    concluded and what the findings expose, so each finding contributes its risk
    section rather than its whole narrative.
    """
    return {
        "planning": context["planning"],
        "statistics": context["statistics"],
        "completion_status": (context.get("completion") or {}).get("status"),
        "preliminary": context["preliminary"],
        "rating_band": band,
        "controls": [
            {
                key: row.get(key)
                for key in ("process", "risk", "risk_rating", "control_conclusion")
            }
            for row in context["rcm"]
        ],
        # The registers' requirements: how they came out, and by name the ones
        # that were not met. Met ones are counted, not listed: a checklist of
        # two hundred is a pattern to read, not a list to recount.
        **(
            {
                "requirements": {
                    "total": context["coverage"]["requirements"],
                    "answered_during_fieldwork": context["coverage"]["requirements_answered"],
                    "assessed_against_policies_for_design_only": context["coverage"][
                        "requirements_assessed_for_design"
                    ],
                    "results": context["coverage"]["requirement_results"],
                    "not_met_or_partly_met": [
                        {"group": entry.get("group"), "requirement": entry.get("criterion"),
                         "result": (entry.get("result") or {}).get("state")}
                        for entry in context.get("criteria") or []
                        if entry.get("kind") == requirement_registers.CRITERIA_KIND
                        and (entry.get("result") or {}).get("state") in ("not_met", "partly_met")
                    ][:_CONCLUSION_REQUIREMENT_LIMIT],
                }
            }
            if context["coverage"]["requirements"]
            else {}
        ),
        "findings": [
            {
                "id": item.get("id"),
                "title": item.get("title"),
                "severity": item.get("severity"),
                "risk": _narrative_section(item, "risk", "effect", "impact"),
            }
            for item in _ordered_findings(context.get("findings") or [])
        ],
        "scope_limitations": _limitation_texts(context),
    }


def _key_findings_call_context(context: dict) -> dict:
    """What the executive-table call may use: only the findings it compresses."""
    return {
        "findings": [
            {
                "finding_id": item.get("id"),
                "title": item.get("title"),
                "severity": item.get("severity"),
                "process": _finding_processes(context, item),
                "narrative": templates_store.strip_guidance(
                    str(item.get("narrative") or "")
                ).strip(),
            }
            for item in _key_findings(context)
        ]
    }


def _drafted_sections(
    workspace: Workspace, context: dict, band: dict, *, run_id: str | None = None,
    model: ModelTurn | None = None,
) -> tuple[dict[str, str], list[str]]:
    """Draft the model-written sections, one bounded call each.

    The calls are independent, so a failed or rejected response costs one
    section its drafted prose and nothing else — the report still assembles from
    records. The findings themselves are never offered to a model here: they are
    auditor-approved text and are copied, not rewritten.
    """
    drafted: dict[str, str] = {}
    warnings: list[str] = []

    def overview() -> None:
        bodies = templates_store.section_bodies(
            _model_turn(
                workspace,
                OVERVIEW_SYSTEM,
                json.dumps(
                    _overview_call_context(workspace, context),
                    ensure_ascii=False,
                    default=str,
                ),
                run_id=run_id,
                model=model,
            )
        )
        for key in (_INTRODUCTION_SECTION_KEY, _SCOPE_SECTION_KEY):
            if body := str(bodies.get(key) or "").strip():
                drafted[key] = body
        if not drafted.keys() & {_INTRODUCTION_SECTION_KEY, _SCOPE_SECTION_KEY}:
            raise ValueError("the response carried neither expected heading")

    def conclusion() -> None:
        parsed = _model_json(
            workspace, CONCLUSION_SYSTEM,
            _conclusion_call_context(context, band), run_id=run_id, model=model,
        )
        rating = str(parsed.get("rating") or "").strip().casefold()
        if band["assignable"] and rating not in band["allowed"]:
            raise ValueError(
                f"the proposed rating '{rating or 'none'}' is not one the recorded "
                f"evidence permits ({', '.join(band['allowed'])})"
            )
        if not band["assignable"] and rating:
            raise ValueError(
                "no overall rating may be assigned while fieldwork remains open"
            )
        body = str(parsed.get("conclusion") or "").strip()
        if not body:
            return
        # The validated `rating` is the claim; the prose is how the report
        # states it, and every reader recovers the rating from the prose. So
        # the prose must say it, in a form `_RATING_CLAIM` reads, and must not
        # say a different one.
        stated = _RATING_CLAIM.search(body)
        stated_rating = (
            next(value for value in stated.groups() if value is not None).casefold()
            if stated else ""
        )
        if stated_rating and stated_rating != rating:
            raise ValueError(
                f"the conclusion states '{stated_rating}' but proposes '{rating or 'none'}'"
            )
        if rating and not stated_rating:
            body = f"**{rating.title()}.** {body}"
        drafted[_CONCLUSION_SECTION_KEY] = body

    def key_findings() -> None:
        parsed = _model_json(
            workspace, KEY_FINDINGS_SYSTEM,
            _key_findings_call_context(context), run_id=run_id, model=model,
        )
        rows = parsed.get("rows")
        if not isinstance(rows, list):
            raise TypeError("the key-findings response carries no `rows` array")
        drafted[_KEY_FINDINGS_SECTION_KEY] = _key_findings_table(context, rows)

    calls = [
        ("introduction and scope", overview),
        ("audit conclusion", conclusion),
    ]
    if _key_findings(context):
        calls.append(("key findings", key_findings))
    for label, call in calls:
        try:
            call()
        except (
            llm.LLMError, json.JSONDecodeError, ValueError, TypeError, KeyError
        ) as error:
            warnings.append(
                f"The {label} section kept its deterministic draft: {error}"
            )
    return drafted, warnings


def _record_activity(
    workspace: Workspace, markdown: str, *, run_id: str | None, sections: list[str]
) -> None:
    profile = llm.agent_status()
    template = templates_store.get_template(workspace, "report")
    append_activity(
        workspace, run_id=run_id, stage="agent:report", task=None, purpose="report_generation",
        provider=profile.get("provider"), model=profile.get("model"), vision_used=False,
        prompt_version="report-v2", template_versions=[{
            "name": "report", "source": template["source"],
            "sha1": hashlib.sha1(template["markdown"].encode("utf-8")).hexdigest(),
        }], knowledge_packs=[], document_ids=[], page_ranges=[], source_hashes=[],
        response_at=_now(), response_hash=hashlib.sha1(markdown.encode("utf-8")).hexdigest(),
        artifact_ref="report:draft",
        disposition="drafted:" + ",".join(sorted(sections)),
    )


def generate(
    workspace: Workspace, *, use_model: bool = True, run_id: str | None = None,
    workflow: dict | None = None, model: ModelTurn | None = None,
) -> dict:
    context = build_context(workspace, workflow=workflow, persist_rollup=True)
    band = rating_band(context)
    sections = _deterministic_sections(workspace, context, band)
    warnings = _coverage_warnings(context["incomplete_coverage"])
    drafted_sections: list[str] = []
    if use_model and (model is not None or llm.agent_status().get("configured")):
        drafted, drafting_warnings = _drafted_sections(
            workspace, context, band, run_id=run_id, model=model
        )
        sections.update(drafted)
        warnings.extend(drafting_warnings)
        drafted_sections = sorted(drafted)
    elif use_model:
        warnings.append("The report model is not configured; deterministic draft used.")
    candidate = _normalize_finding_citations(
        workspace, _assemble(workspace, context, sections)
    )
    candidate = _ensure_preliminary_label(candidate, bool(context.get("preliminary")))
    if drafted_sections:
        _record_activity(
            workspace, candidate, run_id=run_id, sections=drafted_sections
        )

    current = hydrate(workspace)
    had_edits = bool(current["markdown"] and current["edited"])
    timestamp = _now()
    from .artifact_provenance import computed

    # What the draft was assembled from that a reader can check against: the
    # findings it carries and the memorandum (live, so never held stale).
    carried = [
        f"finding:{item['id']}"
        for item in workspace.findings
        if item.get("auditor_confirmed") and item.get("id")
    ]
    workspace.report = {
        **current,
        "provenance": computed(
            workspace, computation="report", derived_from=["planning:apm", *carried]
        ),
        "generated_markdown": candidate,
        "generated_at": timestamp,
        "generated_by_run": run_id,
        "generation_warnings": warnings,
        "workflow_parent_sha1": hashlib.sha1(
            json.dumps(context, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
        ).hexdigest(),
        "updated": timestamp,
    }
    if not had_edits:
        workspace.report["markdown"] = candidate
        workspace.report["edited"] = False
    workspace.save()
    return {
        **payload(workspace),
        "requires_reconcile": had_edits,
        "current_markdown": current["markdown"] if had_edits else candidate,
        "candidate_markdown": candidate,
        "used_model": bool(drafted_sections),
        "drafted_sections": drafted_sections,
    }


def update(workspace: Workspace, changes: dict) -> dict:
    allowed = {"markdown"}
    unknown = set(changes) - allowed
    if unknown:
        raise WorkspaceError(f"Unknown report field: {sorted(unknown)[0]}.")
    current = hydrate(workspace)
    if "markdown" in changes:
        from .artifact_provenance import edited_by_person
        from .workspaces import _editor_id

        current["markdown"] = str(changes["markdown"] or "")
        current["edited"] = current["markdown"] != current["generated_markdown"]
        current["provenance"] = edited_by_person(current, user_id=_editor_id())
    current["updated"] = _now()
    workspace.report = current
    workspace.save()
    return payload(workspace)


def reconcile(workspace: Workspace, action: str) -> dict:
    current = hydrate(workspace)
    if action not in ("keep", "replace"):
        raise WorkspaceError("Report reconciliation action must be 'keep' or 'replace'.")
    if action == "replace":
        current["markdown"] = current["generated_markdown"]
        current["edited"] = False
    else:
        current["edited"] = current["markdown"] != current["generated_markdown"]
    current["updated"] = _now()
    workspace.report = current
    workspace.save()
    return payload(workspace)


def _report_claims(workspace: Workspace, text: str) -> str:
    """The report's own prose, with the copied finding narratives removed.

    A finding's narrative is auditor-authored text the report reproduces
    unchanged, and it legitimately counts the exceptions in its own population —
    "1 exception" in a finding is not a claim that the engagement found one. The
    arithmetic checks govern what the report itself asserts about the
    engagement, so the copied lines come out before they run. Headings survive
    the removal, which is harmless: they carry no figures.

    Table rows come out for the same reason: a Key Findings row compresses one
    finding and counts that finding's cases. Only the report's own prose speaks
    for the engagement as a whole.
    """
    narrative_lines = {
        line.strip()
        for finding in workspace.findings
        for line in templates_store.strip_guidance(
            finding.get("narrative") or ""
        ).splitlines()
        if line.strip()
    }
    return "\n".join(
        line
        for line in str(text).splitlines()
        if line.strip() not in narrative_lines and not line.strip().startswith("|")
    )


def _issue(code: str, severity: str, message: str, refs: list[str] | None = None, *, source: str = "deterministic") -> dict:
    return {"code": code, "severity": severity, "message": message, "refs": refs or [], "source": source}


def quality_checks(
    workspace: Workspace,
    markdown: str | None = None,
    *,
    document_tests: rcm_execution.DocumentTestIndex | None = None,
    completion: dict | None = None,
) -> dict:
    """Read-only support/citation checks over the drafted report.

    ``completion`` is ``rcm_execution.completion`` already computed by the
    caller over this same workspace instance and ``document_tests``. Its
    roll-up has left every row's result current on that instance, so the
    checks can reuse it.

    The pass below resolves the same Document Test scope once per finding —
    ``support_issues`` asks for the set of known test IDs, which lists and
    hydrates every test — so a workspace with 35 findings re-materialized all
    of them 35 times.  Nothing here writes a test, so the whole pass runs
    inside the memoization scope that ``doc_tests`` already provides for
    exactly this fan-out.
    """
    with doc_tests.request_cache_scope():
        index = document_tests or rcm_execution.document_test_index(workspace)
        text = hydrate(workspace)["markdown"] if markdown is None else str(markdown)
        issues, supported = _support_checks(workspace, index, text)
        if completion is None:
            completion = rcm_execution.completion(workspace, document_tests=index)
        return _finish_quality_checks(workspace, text, issues, supported, completion)


def _support_checks(
    workspace: Workspace, document_tests: rcm_execution.DocumentTestIndex, text: str
) -> tuple[list[dict], list[dict]]:
    issues: list[dict] = []
    in_scope = _Criteria(workspace, document_tests)
    known_criteria = {item.ref for item in in_scope.items}
    known_tests = {
        str(test.get("id")): item.ref
        for item in in_scope.items
        for test in in_scope.tests(item)
    }
    cited_findings = _finding_citations(text)
    supported_findings = []
    for finding in workspace.findings:
        ref = f"finding:{finding['id']}"
        if finding_consolidation.is_absorbed(finding):
            # Reported under its lead, so it is neither a draft the report
            # lacks nor a finding the report should carry. A confirmed absorbed
            # finding is a contradiction the routes refuse; if one is on disk
            # anyway, the report must not be verifiable over it.
            if finding.get("auditor_confirmed"):
                issues.append(_issue(
                    "absorbed_finding_confirmed", "error",
                    f"{finding['id']} is absorbed into "
                    f"{(finding.get('consolidation') or {}).get('into')} but is auditor-confirmed; "
                    "restore it or withdraw the confirmation.",
                    [ref],
                ))
            continue
        blockers = support_issues(workspace, finding)
        if not finding.get("auditor_confirmed"):
            issues.append(_issue(
                "finding_draft", "error",
                f"{finding['id']} remains a draft and cannot support report conclusions.", [ref],
            ))
        if blockers:
            issues.append(_issue(
                "unsupported_finding", "error",
                f"{finding['id']} lacks formal support: {'; '.join(blockers)}.", [ref],
            ))
        if finding.get("auditor_confirmed") and not blockers:
            supported_findings.append(finding)
        for cited in criteria.finding_refs(finding):
            if cited not in known_criteria:
                code = "broken_rcm_ref" if criteria.parse(cited)[0] == "rcm" else "broken_criteria_ref"
                issues.append(_issue(code, "error", f"{finding['id']} references missing {criteria.label(cited)}.", [ref]))
        for test_id in finding.get("test_refs") or []:
            if test_id not in known_tests:
                issues.append(_issue("broken_test_ref", "error", f"{finding['id']} references missing test {test_id}.", [ref]))
        for anchor in finding.get("evidence_refs") or []:
            resolved = artifact(workspace, anchor.get("source_kind"), anchor.get("source_id"))
            if resolved is None:
                issues.append(_issue("broken_evidence", "error", f"{finding['id']} has a broken evidence reference.", [ref, str(anchor.get('id'))]))
            elif anchor.get("source_sha1") != resolved["sha1"]:
                # Advisory, not blocking. Whether a changed source still supports
                # the finding is the auditor's call — ``update_finding`` already
                # lets them confirm it after considering the warning, so holding
                # the report to a stricter rule than the finding itself would
                # leave an audit permanently unverifiable over a judgment call.
                issues.append(_issue("stale_evidence", "warning", f"{finding['id']} evidence {anchor.get('id')} no longer matches its source hash.", [ref, str(anchor.get('id'))]))
        if text and finding in supported_findings and finding["id"] not in cited_findings:
            issues.append(_issue("finding_missing_from_report", "warning", f"{finding['id']} is not cited in the report.", [ref]))

    observed_doc_tests = {
        str(item.get("test_id") or "")
        for item in workspace.observations
        if str(item.get("execution_ref") or "").startswith("doctest:")
        and item.get("outcome") == "exception"
    }
    observed_cycle_items = {
        (str(item.get("test_id") or ""), str(item.get("cycle_item_id") or ""))
        for item in workspace.observations
        if item.get("outcome") == "exception" and item.get("cycle_item_id")
    }
    for test in document_tests.tests:
        if doc_tests.is_cycle_test(test):
            exceptions = [
                item
                for item in test.get("items") or []
                if doc_tests.item_execution_current(test, item)
                and doc_tests.item_disposition_current(test, item)
                and (item.get("disposition") or {}).get("state") == "exception"
            ]
            missing = [
                item
                for item in exceptions
                if (str(test["id"]), str(item["id"])) not in observed_cycle_items
            ]
        else:
            exceptions = [
                item for item in test.get("items") or []
                if item.get("state") == "exception"
            ]
            missing = exceptions if exceptions and test["id"] not in observed_doc_tests else []
        if missing:
            issues.append(_issue(
                "unresolved_exception", "error",
                f"{counted(len(missing), 'exception item')} in {test['id']} "
                f"{verb(len(missing), 'has', 'have')} no current RCM observation.",
                [f"doctest:{test['id']}"],
            ))
    # Two findings that restate each other become two rows of the executive
    # table, which reads to management as two problems. The pair need not share
    # an RCM row — the same underlying weakness is often observed through more
    # than one control — so titles are compared across every confirmed finding.
    # Whether they are genuinely distinct is the auditor's call, so this is
    # advisory: it points at the pair rather than merging or hiding either.
    for first, second in itertools.combinations(supported_findings, 2):
        similarity = difflib.SequenceMatcher(
            None, _comparable_title(first), _comparable_title(second)
        ).ratio()
        if similarity >= _DUPLICATE_TITLE_RATIO:
            issues.append(_issue(
                "duplicate_finding", "warning",
                f"{first['id']} and {second['id']} report near-identical findings; "
                "consider merging them or distinguishing them.",
                [f"finding:{first['id']}", f"finding:{second['id']}"],
            ))
    # Suggested consolidations nobody has decided are advisory, like the title
    # check above: the report carries every undecided draft as it always did,
    # and this points at the review the auditor has not yet made.
    undecided = finding_consolidation.undecided_groups(
        finding_consolidation.load(workspace, finding_consolidation.basis_sha1(workspace))
    )
    if undecided:
        issues.append(_issue(
            "unreviewed_consolidation", "warning",
            f"{counted(len(undecided), 'suggested consolidation')} "
            f"{verb(len(undecided), 'awaits', 'await')} a decision on the Findings page; "
            "the report carries the findings separately until then.",
            [
                f"observation:{observation_id}"
                for group in undecided
                for observation_id in group.get("observation_ids") or []
            ],
        ))
    exception_count = sum(int(item.get("exception_count") or 0) for item in workspace.observations)

    if not text.strip():
        issues.append(_issue("report_empty", "warning", "The report has not been drafted yet."))
    for match in _FINDING_QUERY.finditer(text.replace(r"\&", "&")):
        if not any(item.get("id") == match.group(1) for item in workspace.findings):
            issues.append(_issue("broken_report_citation", "error", f"The report cites missing finding {match.group(1)}.", [f"finding:{match.group(1)}"]))
    claims = _report_claims(workspace, text)
    finding_claim = re.search(r"\b(\d+)\s+(?:draft\s+)?finding\(s\)|\b(\d+)\s+findings?\b", claims, re.IGNORECASE)
    if finding_claim:
        claimed = int(next(value for value in finding_claim.groups() if value is not None))
        if claimed != len(supported_findings):
            issues.append(_issue("report_arithmetic", "error", f"The report states {claimed} findings but {len(supported_findings)} are auditor-confirmed and supported."))
    exception_claim = re.search(r"\b(\d+)\s+exceptions?\b", claims, re.IGNORECASE)
    if exception_claim and int(exception_claim.group(1)) != exception_count:
        issues.append(_issue("report_arithmetic", "error", f"The report states {exception_claim.group(1)} exceptions but {exception_count} are stored."))
    number_words = {
        "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
        "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    }
    risk_distribution = {
        rating: sum(
            str(item.get("risk_rating") or "").casefold() == rating
            for item in workspace.rcm
        )
        for rating in ("critical", "high", "medium", "low")
    }
    risk_count_text = "\n".join(
        line
        for line in claims.splitlines()
        if "risk distribution" in line.casefold() or "rcm" in line.casefold()
    )
    for rating, actual in risk_distribution.items():
        claims = []
        for match in re.finditer(
            rf"\b(\d+|{'|'.join(number_words)})\s+{rating}(?:[-\s]+risk)?\b"
            rf"|\b{rating}(?:[-\s]+risk)?\s*[:=\-–—]?\s*(\d+)\b",
            risk_count_text,
            re.IGNORECASE,
        ):
            raw = next(value for value in match.groups() if value is not None).casefold()
            claims.append(int(raw) if raw.isdigit() else number_words[raw])
        if any(claim != actual for claim in claims):
            issues.append(_issue(
                "report_risk_arithmetic", "error",
                f"The report's {rating}-risk count conflicts with the "
                f"{counted(actual, 'RCM row')} stored.",
                [f"rcm:{item['id']}" for item in workspace.rcm if str(item.get("risk_rating") or "").casefold() == rating],
            ))
    limitations = [
        (item, test)
        for item in in_scope.items
        for test in in_scope.tests(item)
        if str(test.get("scope_limitations") or "").strip()
    ]
    if limitations and "limitation" not in text.lower():
        issues.append(_issue(
            "missing_limitations", "warning",
            "Recorded test scope limitations are not disclosed in the report.",
            [f"test:{test['id']}" for _row, test in limitations],
        ))
    return issues, supported_findings


def _finish_quality_checks(
    workspace: Workspace, text: str, issues: list[dict], supported_findings: list[dict],
    completion: dict,
) -> dict:
    if completion["status"] != "completed" and text.strip() and "preliminary" not in text.casefold():
        issues.append(_issue(
            "preliminary_label_missing", "error",
            "Open fieldwork remains, so the report must be clearly labelled as a preliminary working draft.",
        ))
    # The rating is the one claim a reader cannot check against the evidence
    # themselves, so an assigned rating is held to the band the records permit.
    # Only optimism is an error: a rating at or below the ceiling is auditor
    # judgment the evidence does not contradict. The band is computed from the
    # three inputs it needs rather than from a full report context, because this
    # runs on every report read and a context build is not free.
    band = rating_band({
        "preliminary": completion["status"] != "completed",
        "findings": supported_findings,
        # Read after the roll-up, which leaves each row's result current.
        "criteria": [
            item.as_dict()
            for item in criteria.items(
                workspace, procedures=False, files=criteria.sources(workspace)
            )
        ],
    })
    claim = _RATING_CLAIM.search(text)
    claimed = (
        next(value for value in claim.groups() if value is not None).casefold()
        if claim
        else ""
    )
    if claimed and not band["assignable"]:
        issues.append(_issue(
            "report_rating_unsupported", "error",
            f"The report assigns a '{claimed.title()}' rating, but no overall rating "
            f"can be assigned while {'; '.join(band['reasons'])}.",
        ))
    elif claimed and claimed not in band["allowed"]:
        issues.append(_issue(
            "report_rating_unsupported", "error",
            f"The report assigns a '{claimed.title()}' rating, but the recorded "
            f"evidence supports no better than '{str(band['ceiling']).title()}': "
            f"{'; '.join(band['reasons'])}.",
        ))

    counts = {level: sum(item["severity"] == level for item in issues) for level in ("error", "warning", "info")}
    return {"checked_at": _now(), "issues": issues, "counts": counts, "ok": counts["error"] == 0}


def editorial_review(workspace: Workspace) -> dict:
    result = quality_checks(workspace)
    if not llm.agent_status().get("configured"):
        result["editorial"] = [_issue("editorial_unavailable", "info", "Optional editorial review is unavailable because the report model is not configured.", source="editorial")]
        return result
    prompt = (
        "[agent:report_editorial]\nReview wording only. Return one JSON object only with an `issues` "
        "array of objects. Each issue object has string `code`, severity (`warning` or `info`), "
        "string `message`, and `refs` as an array of strings. Do not return prose outside the JSON "
        "object or a Markdown fence. Flag unclear wording, duplicate findings, severity "
        "inconsistency, or tone. Do not clear deterministic issues."
    )
    try:
        with debug_store.trace_context(
            workspace_id=workspace.id, workspace_root=str(workspace.root), stage="agent:report_editorial",
            purpose="report_editorial_review", artifact_refs=["report:draft"],
        ):
            message = llm.chat(
                [{"role": "system", "content": prompt}, {"role": "user", "content": json.dumps({"report": hydrate(workspace)["markdown"], "findings": [_safe_finding(item) for item in workspace.findings]}, ensure_ascii=False)}],
                profile="agent",
            )
        parsed = json.loads(str(message.get("content") or "{}"))
        editorial = []
        if not isinstance(parsed, dict):
            raise TypeError("editorial response must be an object")
        issues = parsed.get("issues")
        if not isinstance(issues, list) or any(not isinstance(item, dict) for item in issues):
            raise TypeError("issues must be an array of objects")
        for item in issues:
            severity = item.get("severity") if item.get("severity") in ("warning", "info") else "info"
            refs = item.get("refs")
            if not isinstance(refs, list) or any(not isinstance(ref, str) for ref in refs):
                raise TypeError("issue refs must be an array of strings")
            editorial.append(_issue(str(item.get("code") or "editorial_note"), severity, str(item.get("message") or ""), refs, source="editorial"))
        result["editorial"] = editorial
    except (llm.LLMError, json.JSONDecodeError, TypeError) as error:
        result["editorial"] = [_issue("editorial_unavailable", "info", f"Optional editorial review could not be completed: {error}", source="editorial")]
    return result


def payload(workspace: Workspace) -> dict:
    current = hydrate(workspace)
    return {**current, "quality": quality_checks(workspace)}


def page(workspace: Workspace) -> dict:
    """The draft, its checks and their context share one read-only rollup."""
    with doc_tests.request_cache_scope():
        index = rcm_execution.document_test_index(workspace)
        current = hydrate(workspace)
        # A rollup can synthesize observations in memory. An exception with no
        # observation on disk must still be flagged when opening the report.
        issues, supported = _support_checks(workspace, index, current["markdown"])
        context = _build_context(workspace, index)
        quality = _finish_quality_checks(
            workspace, current["markdown"], issues, supported, context["completion"]
        )
        return {"report": {**current, "quality": quality}, "context": context}
