"""Where an engagement stands, heading by heading (docs/ui-redesign.md §5.5).

The binder layout's Overview: one state and a few figures per heading of the
binder rail, in the rail's order — Sources, then Workpapers with each matrix
and register under Criteria — drawn from what the engagement holds rather than
from a controls audit's fixed stages. A checklist engagement shows a register
and no matrix; a data review shows tables and memos and nothing else. Nothing
here is a stage the engagement owes.

States are the five the frontend draws (``ui/UiStateIcon.vue``): ``done``,
``next``, ``attention``, ``waiting`` and ``not_started``; ``Other`` carries
none, since it is never a step. At most one heading is ``next``, and only
where the files imply it without a guess (``_next``): unread documents, then
untested criteria, then exceptions with no finding, then confirmed findings
with no report. Which workpaper to start once the sources are in is the
auditor's choice, so that fork is reported (``fork``) and never chosen.

Staleness is not read here: it is said on the page of the workpaper it
affects. The record (``engagement_record``) keeps its own spine for the
classic layout until the binder replaces it.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from . import (
    analysis_memos,
    control_gaps,
    criteria,
    doc_tests,
    engagement_record,
    finding_consolidation,
    rcm_execution,
    rcm_files,
    requirement_registers,
    sign_off,
)
from .workspaces import Workspace

#: ``criteria`` result states, in the order a bar draws them.
BAR_ORDER = ("met", "partly_met", "not_met", "no_control", "not_applicable", "no_conclusion")


def _row(row_id: str, label: str, state: str | None, figures: list[str], **extra: Any) -> dict:
    return {"id": row_id, "label": label, "state": state, "figures": figures, **extra}


def _plural(count: int, one: str, many: str | None = None) -> str:
    return f"{count} {one if count == 1 else (many or one + 's')}"


def _readiness(workspace: Workspace) -> dict[str, dict]:
    """The stages' own readiness, as the record reads it (cached per revision)."""
    try:
        return engagement_record.stage_readiness(workspace)
    except Exception:
        return {}


def _unread_documents(readiness: dict[str, dict]) -> int:
    """Documents the pipeline has still to read: extract, read as evidence, or
    analyse for planning — each by that stage's own count."""
    text = readiness.get("documents.text_ready") or {}
    evidence = readiness.get("documents.evidence_read") or {}
    analysis = readiness.get("documents.analysis_generated") or {}
    return (
        int(text.get("unextracted") or 0)
        + max(int(evidence.get("evidence") or 0) - int(evidence.get("read") or 0), 0)
        + max(int(analysis.get("documents") or 0) - int(analysis.get("generated") or 0), 0)
    )


def _needs_a_person(workspace: Workspace) -> dict:
    """The review queue consolidated by act, with changed groups first."""
    try:
        queue = sign_off.queue(workspace)
    except Exception:
        return {"count": 0, "items": []}
    items = []
    for group in queue["groups"]:
        group_items = group["items"]
        has_changed = any(item["state"] == "changed_since" for item in group_items)
        single = group_items[0] if len(group_items) == 1 else None
        items.append({
            "kind": group["kind"],
            "act": group["act"],
            "id": single["id"] if single else group["kind"],
            "title": single["title"] if single else group["label"],
            "count": group["count"],
            "state": "changed_since" if has_changed else "open",
        })
    items.sort(key=lambda item: sign_off.AWAITING.index(item["state"]))
    return {"count": queue["count"], "items": items}


def _bar(items: list[criteria.Item]) -> dict[str, int]:
    tally: Counter[str] = Counter()
    for item in items:
        # A risk with no control is not met, and not a control found wanting:
        # the matrix counts it apart.
        state = "no_control" if item.result.label == control_gaps.CONCLUSION else item.result.state
        tally[state] += 1
    return {state: tally[state] for state in BAR_ORDER if tally[state]}


def _criteria_rows(workspace: Workspace, items: list[criteria.Item]) -> list[dict]:
    """One row per matrix and register that holds criteria, matrices first."""
    by_file: dict[str, list[criteria.Item]] = {}
    for item in items:
        by_file.setdefault(item.file_id, []).append(item)
    rows: list[dict] = []
    for matrix in rcm_files.instances(workspace):
        file_id = f"{rcm_files.KIND}.{matrix['id']}"
        held = by_file.get(file_id, [])
        if held:
            rows.append(_criteria_row(file_id, str(matrix.get("title") or "Risk and control matrix"), "rcm", held))
    for register in requirement_registers.registers(workspace):
        file_id = f"{requirement_registers.KIND}.{register['id']}"
        rows.append(_criteria_row(
            file_id, str(register.get("title") or register["id"]), "register", by_file.get(file_id, []),
        ))
    return rows


def _criteria_row(file_id: str, title: str, kind: str, items: list[criteria.Item]) -> dict:
    concluded = sum(1 for item in items if item.result.state in criteria.CONCLUDED_STATES)
    bar = _bar(items)
    unit = ("row", "rows") if kind == "rcm" else ("requirement", "requirements")
    if not items:
        state = "not_started"
    elif bar.get("not_met") or bar.get("no_control"):
        state = "attention"
    elif concluded == len(items):
        state = "done"
    else:
        # Written, and waiting on its tests or its answers.
        state = "waiting"
    figures = [_plural(len(items), *unit)]
    if items:
        figures.append(f"{concluded} {'concluded' if kind == 'rcm' else 'answered'}")
    return _row(file_id, title, state, figures, kind=kind, bar=bar)


def overview(workspace: Workspace) -> dict:
    """Overview's status: who needs a person, then each heading in rail order."""

    with doc_tests.request_cache_scope():
        return _overview(workspace)


def _overview(workspace: Workspace) -> dict:

    readiness = _readiness(workspace)
    planning = workspace.planning or {}

    documents = len(workspace.documents)
    unread = _unread_documents(readiness) if documents else 0
    tables = len(workspace.table_names())

    memorandum = bool(str(planning.get("apm_markdown") or "").strip())
    memos = len(analysis_memos.written(workspace))
    analyses = len(workspace.analyses)

    linked = criteria.Tests(workspace)
    items = criteria.items(workspace, tests=linked)
    criteria_rows = _criteria_rows(workspace, items)
    matrices = [row for row in criteria_rows if row["kind"] == "rcm"]
    registers = [row for row in criteria_rows if row["kind"] == "register"]

    # Counted from the tests linked to each criterion as they stand, not from
    # the last roll-up: tests written and run before any roll-up are tests.
    procedures = [procedure for item in items for procedure in item.procedures]
    tests = len(procedures)
    open_request_ids = {
        str(req.get("id") or "")
        for req in workspace.evidence_requests
        if req.get("status") == "open"
    }
    data_test_count = 0
    doc_test_count = 0
    run = 0
    exceptions = 0
    waiting_evidence = 0
    concluded_unrun = 0
    unsettled = 0
    for procedure in procedures:
        record = linked.records[procedure.ref]
        if procedure.kind == "datatest":
            data_test_count += 1
            executed = rcm_execution.data_test_has_durable_result(record)
        else:
            doc_test_count += 1
            executed = rcm_execution.doc_test_has_durable_result(record)
        if executed:
            run += 1
            exceptions += rcm_execution.test_exceptions(procedure.kind, record)
            continue
        auditor_concluded = (
            str(record.get("control_conclusion_source") or "none") == "auditor"
            and str(record.get("control_conclusion") or "no_conclusion") != "no_conclusion"
        )
        has_open_request = procedure.kind == "doctest" and any(
            str(req_id) in open_request_ids
            for item_rec in record.get("items") or []
            for req_id in item_rec.get("evidence_request_ids") or []
        )
        is_waiting = procedure.kind == "doctest" and (
            has_open_request
            or doc_tests.evidence_blocked(record, open_request_ids=open_request_ids)
        )
        if is_waiting:
            waiting_evidence += 1
            if not auditor_concluded:
                unsettled += 1
        elif auditor_concluded:
            concluded_unrun += 1
        else:
            unsettled += 1
    untested = bool(items) and (
        any(not item.procedures for item in items) or unsettled > 0
    )
    testing_metrics = (
        {
            "specified": tests,
            "data_tests": data_test_count,
            "doc_tests": doc_test_count,
            "run": run,
            "exceptions": exceptions,
            "waiting_evidence": waiting_evidence,
            "concluded_unrun": concluded_unrun,
        }
        if tests
        else None
    )

    findings = [item for item in workspace.findings if not finding_consolidation.is_absorbed(item)]
    confirmed = sum(1 for item in findings if item.get("auditor_confirmed"))
    drafted = readiness.get("findings.drafted") or {}
    undrafted = exceptions > 0 and drafted.get("state") not in (None, "satisfied")
    # A draft that exists is filed; whether it is current is said on its page.
    try:
        report = bool(engagement_record._report_markdown(workspace).strip())
    except Exception:
        report = (readiness.get("report.working_draft") or {}).get("state") == "satisfied"

    has_workpaper = memorandum or memos or bool(criteria_rows)
    fork = bool(documents or tables) and not has_workpaper and not unread

    # The one step the files imply, in the order the work runs.
    candidates = [
        ("documents", unread > 0),
        ("testing", untested),
        ("findings", undrafted),
        ("report", confirmed > 0 and not report),
    ]
    next_id = next((row_id for row_id, applies in candidates if applies), None)

    def state(row_id: str, otherwise: str | None) -> str | None:
        return "next" if row_id == next_id else otherwise

    sources = [
        _row("documents", "Documents", state("documents", "attention" if unread else "done" if documents else "not_started"),
             [str(documents), f"{unread} unread"] if unread else ([str(documents)] if documents else [])),
        _row("data", "Data", "done" if tables else "not_started", [_plural(tables, "table")] if tables else []),
    ]

    testing_state = (
        "waiting" if not items
        else "attention" if exceptions and not untested
        else "done" if not untested
        else "waiting"
    )
    findings_state = (
        "waiting" if not findings and not exceptions
        else "not_started" if not findings
        else "done" if confirmed == len(findings)
        else "waiting"
    )
    workpapers = [
        _row("planning", "Planning memorandum", "done" if memorandum else "not_started", []),
        _row("analysis", "Data analysis", "done" if memos else ("not_started" if tables else "waiting"),
             [part for part in (
                 _plural(memos, "memo") if memos else "",
                 _plural(analyses, "analysis", "analyses") if analyses else "",
             ) if part]),
        _row("criteria", "Criteria", None, [], children=[
            *(matrices or [_row("rcm", "Risk & control matrix", "not_started", [], kind="rcm", empty=True)]),
            *(registers or [_row("registers", "Requirement registers", "not_started", [], kind="register", empty=True)]),
        ]),
        _row(
            "testing",
            "Testing",
            state("testing", testing_state),
            [f"{run}/{tests} run", _plural(exceptions, "exception")] if tests else [],
            **({"testing": testing_metrics} if testing_metrics else {}),
        ),
        _row("findings", "Findings", state("findings", findings_state),
             [str(len(findings)), f"{confirmed} confirmed", f"{len(findings) - confirmed} draft"] if findings else []),
        _row("report", "Draft report", state("report", "done" if report else "waiting" if not confirmed else "not_started"), []),
    ]

    context = planning.get("context") if isinstance(planning.get("context"), dict) else {}
    return {
        "name": workspace.name,
        "entity": str(context.get("entity") or ""),
        "period": str(context.get("period") or ""),
        "needs_a_person": _needs_a_person(workspace),
        "sections": [
            {"id": "sources", "label": "Sources", "rows": sources},
            {"id": "workpapers", "label": "Workpapers", "rows": workpapers},
        ],
        "next": next_id,
        "fork": fork,
    }


def card_progress(workspace: Workspace) -> dict:
    """Compact 4-segment progress summary for the engagement index card,
    derived from :func:`overview` so Home and Overview never disagree."""

    from . import projection_cache

    data = projection_cache.cached(
        workspace.root, "engagement_overview", lambda: overview(workspace)
    )
    rows: dict[str, dict] = {}
    for section in data.get("sections") or []:
        for row in section.get("rows") or []:
            rows[str(row["id"])] = row
            for child in row.get("children") or []:
                rows[str(child["id"])] = child

    docs = rows.get("documents") or {}
    tables = rows.get("data") or {}
    has_docs = bool(docs.get("figures"))
    has_tables = bool(tables.get("figures"))
    if docs.get("state") in ("attention", "next"):
        sources_state = "attention"
    elif has_docs or has_tables:
        sources_state = "complete"
    else:
        sources_state = "not_started"

    criteria_children = [
        child for child in (rows.get("criteria") or {}).get("children") or []
        if not child.get("empty")
    ]
    analysis = rows.get("analysis") or {}
    planning = rows.get("planning") or {}
    if criteria_children:
        c_states = [str(child.get("state") or "not_started") for child in criteria_children]
        work_label = "Criteria"
        work_state = (
            "attention" if "attention" in c_states
            else "complete" if all(s == "done" for s in c_states)
            else "in_progress"
        )
    elif analysis.get("state") == "done" or analysis.get("figures"):
        work_label = "Analysis"
        work_state = "complete" if analysis.get("state") == "done" else "in_progress"
    elif planning.get("state") == "done":
        work_label = "Planning"
        work_state = "complete"
    else:
        work_label = "Planning"
        work_state = "not_started"

    testing = rows.get("testing") or {}
    findings = rows.get("findings") or {}
    has_tests = bool(testing.get("figures"))
    has_findings = bool(findings.get("figures"))
    if has_tests:
        t_state = str(testing.get("state") or "not_started")
        exec_label = "Testing"
        exec_state = (
            "attention" if t_state == "attention"
            else "complete" if t_state == "done"
            else "in_progress"
        )
    elif has_findings:
        f_state = str(findings.get("state") or "not_started")
        exec_label = "Findings"
        exec_state = "complete" if f_state == "done" else "in_progress"
    else:
        exec_label = "Testing"
        exec_state = "not_started"

    report_row = rows.get("report") or {}
    r_state = str(report_row.get("state") or "not_started")
    report_state = (
        "complete" if r_state == "done"
        else "in_progress" if (r_state == "next" or has_findings)
        else "not_started"
    )

    return {
        "segments": [
            {"id": "sources", "label": "Sources", "state": sources_state},
            {"id": "work", "label": work_label, "state": work_state},
            {"id": "execution", "label": exec_label, "state": exec_state},
            {"id": "report", "label": "Report", "state": report_state},
        ],
        "awaiting_review": int((data.get("needs_a_person") or {}).get("count") or 0),
    }
