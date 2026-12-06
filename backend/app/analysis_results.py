"""The saved-analysis execution contract: run it, bound it, classify it.

One compact ``last_result`` per saved analysis is the durable, audit-meaningful
record of what a procedure concluded. This module owns that contract end to end
— computing it (:func:`execute_analysis`), projecting it
(:func:`bounded_result`), recording it (:func:`record_analysis_result`), and
giving it a consistent freshness and summary meaning — so the two callers that
produce results agree by construction rather than by convention: the auditor
pressing Run in the Analysis tab, and the analysis workflow's execution
capability.

Only the shape, verdict, and the analytics service's own bounded label/value
statistics are retained. The computed frame, its rows, and any stdout stay
local: a saved analysis is a rerunnable spec, and re-running it is how the data
is seen.
"""

from __future__ import annotations

import hashlib
import json
import math
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone

from .text import counted
from . import artifact_provenance
from .workspace_transactions import (
    complete_linked_write,
    mutate,
    prepare_linked_write,
    rollback_linked_write,
)
from .workspaces import (
    Workspace,
    WorkspaceError,
    analysis_evidence_path,
    sync_workspace,
    write_json_atomic,
)


# What a recorded result concluded. Freshness is not one of these: a procedure
# whose definition has changed since it ran still concluded what it concluded,
# and ``analysis_result_state`` answers separately whether that still stands.
# Collapsing the two lost every verdict the moment a definition was edited —
# sixteen procedures holding exceptions all read as "rerun required" and the
# exceptions were counted nowhere.
SUMMARY_CLASSES = (
    "exception",
    "unusual",
    "execution_error",
    "clear",
    "informational",
    "not_run",
)

# Stats are the only aggregate payload that crosses into durable state, and
# only as the bounded label/value pairs the analytics service already computed.
MAX_RESULT_STATS = 8

# Flagged rows are the second, and they are deliberately different in kind: a
# procedure that concludes "1 row is backdated" is not reviewable until the
# auditor can see *which* row. Every exception-producing analytics test already
# computes that frame; the cap matches ``data_tests.EXCEPTION_ROWS`` so a Data
# Test and a saved analysis retain the same amount of evidence for the same
# finding. The rows never live on the definition — see
# ``workspaces.analysis_evidence_path`` for why.
EXCEPTION_ROWS = 200

# An auditor-initiated execution is a first-class result, not a lesser one, but
# it belongs to no agent run. The prefix keeps the two origins distinguishable
# wherever a result is attributed without adding a second contract field.
MANUAL_RUN_PREFIX = "manual_"

# A procedure that flags nearly everything it tested has not found exceptions —
# it has described its population, usually because it set two things against
# each other that were never meant to agree. Left unmarked this is the most
# dangerous shape a result can take: the count is large, the verdict says
# "fail", and the finding reads as systemic.
#
# Set from where the two populations actually separate rather than at a round
# number. Across a real engagement the saturated results cluster at 87–100% and
# the next comparison result down sits near a third; anything between is a
# procedure that found a great deal and still left most of its rows alone.
SATURATION_THRESHOLD = 0.8

# Saturation only proves nothing was measured where flagging everything cannot
# itself be the finding. A completeness test flagging every row found a wholly
# blank column; a duplicates test flagging every row found a frame with no
# unique key; a sign scan flagging every row found an all-negative amount
# column. Those are findings, and suppressing them would be worse than the
# noise this guards against. The tests below are different in kind: each sets
# values against something else — another column, or the rest of their own
# distribution — so separating nothing means the something else was wrong.
#
# ``compare_columns`` is the clearest case of that kind and was missing while it
# was the most-proposed test in the library. A comparison breached by every row
# has not found a population in breach; it has been given two columns that do
# not stand in the relationship it was asked to check — a payment status set
# against a vendor status, neither of which was ever going to equal the other.
# Three such results reached `fail` on one engagement, each reading as a total
# control failure. A comparison the sweep nominated cannot land here: those are
# admitted only where the relationship already holds on 85% of rows.
SATURATION_SENSITIVE_TESTS = frozenset(
    {"compare_columns", "date_lag", "outliers", "rare_values"}
)

_SATURATION_WORDING: dict[str, str] = {
    "compare_columns": (
        "so the relationship it asked for holds on no row at all; two columns "
        "that never stand in it are not two sides of one comparison, they are "
        "two different facts"
    ),
    "date_lag": (
        "so the ordering it checked holds for the whole frame; a date pair that "
        "never runs the other way is two unrelated dates, not backdating"
    ),
    "outliers": (
        "so the bound sits outside the data it was computed from and nothing is "
        "being distinguished from anything"
    ),
    "rare_values": (
        "so every value in the column is rare by the threshold given; where a "
        "column is unique per row this measures nothing"
    ),
}

# Saturation is one way to establish nothing. Its opposite is the other, and it
# is the more common: a test whose flagged share is simply what chance produces.
# A weekend scan is the pure case — two days in seven are a weekend, so about
# 29% of any ordinary spread of dates falls on one, and reporting that as
# "13 of 39 vendor approvals were dated on a weekend" describes the calendar.
#
# Only tests with an analytically knowable null rate belong here. An IQR fence's
# expected share depends on the shape of the distribution it was computed from
# and is not knowable in advance, so `outliers` is deliberately absent: it is
# classified `screening` in the registry, which is the honest statement about it.
BASE_RATE_TESTS: dict[str, tuple[float, str]] = {
    "weekend_activity": (
        2 / 7,
        "two days in seven are a weekend, so any ordinary spread of dates lands "
        "about this share on one",
    ),
}

# How far above chance a result must sit to have distinguished its population.
# Expressed in standard errors of the null rate rather than as a fixed margin,
# because the same share means different things at different sizes: 33% weekend
# activity is unremarkable across 39 rows and would be a real finding across
# 3,900. Two is the conventional bar and, at the sizes an engagement actually
# produces, it clears a genuinely elevated rate comfortably — a column with 60%
# weekend dates stays informative at every population above about 20 rows.
BASE_RATE_SIGMA = 2.0


def _chance_reason(test: str, *, denominator: int, rate: float) -> str | None:
    """Why a flagged share is indistinguishable from chance, if it is."""
    entry = BASE_RATE_TESTS.get(test)
    if entry is None:
        return None
    expected, wording = entry
    spread = math.sqrt(expected * (1 - expected) / denominator)
    if spread and rate >= expected + BASE_RATE_SIGMA * spread:
        return None
    return (
        f"flags {rate:.0%} of the {denominator:,} rows it tested against "
        f"{expected:.0%} expected by chance — {wording}, and this result does "
        "not stand clear of that"
    )


def uninformative_reason(
    analysis: Mapping[str, object],
    *,
    exception_count: int,
    denominator: int | None,
    rate: float | None,
) -> str | None:
    """Why this result establishes nothing, or ``None`` if it establishes something.

    Computed rather than judged. A reader shown a 96% exception rate can work
    this out, but only if they stop to divide — and the whole failure mode is
    that nobody does. The same holds at the other end, where the arithmetic a
    reader would have to do is against a rate they would first have to know.
    """
    if not denominator or not exception_count or rate is None:
        return None
    # Checked before the saturation threshold, not after: a result that
    # establishes nothing because it matches chance is nowhere near saturated,
    # so the threshold below would return early and never reach it.
    chance = _chance_reason(
        str((analysis.get("spec") or {}).get("test") or ""),
        denominator=denominator,
        rate=rate,
    )
    if chance is not None:
        return chance
    if rate < SATURATION_THRESHOLD:
        return None
    share = f"{rate:.0%} of the {denominator:,} rows it tested"
    if str(analysis.get("kind") or "") == "python":
        policy = str((analysis.get("outcome_policy") or {}).get("mode") or "")
        if policy != "exception_rows":
            return None
        return (
            f"returns {share} as potential exceptions, so the code never "
            "narrowed the frame to an exception; the count is the population"
        )
    test = str((analysis.get("spec") or {}).get("test") or "")
    if test in SATURATION_SENSITIVE_TESTS:
        return f"flags {share}, {_SATURATION_WORDING[test]}"
    return None


def manual_run_id() -> str:
    """Return the run identity for an execution the auditor started."""

    return f"{MANUAL_RUN_PREFIX}{uuid.uuid4().hex[:12]}"


def is_manual_run(run_id: object) -> bool:
    return str(run_id or "").startswith(MANUAL_RUN_PREFIX)


def _plain_json(value: object) -> object:
    if isinstance(value, Mapping):
        return {str(key): _plain_json(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain_json(item) for item in value]
    return value


def _sha1(value: object) -> str:
    encoded = json.dumps(
        _plain_json(value), sort_keys=True, separators=(",", ":"), default=str
    )
    return hashlib.sha1(encoded.encode("utf-8")).hexdigest()


def analysis_input_sha1(workspace: Workspace, analysis: Mapping[str, object]) -> str:
    """Fingerprint the definition and local frames an execution depended on.

    Legacy Python analyses receive all workspace frames in the sandbox.  They may use
    bare frame variables, so their dependency set is deliberately conservative:
    every available frame participates in the fingerprint.  That can request an
    extra rerun after unrelated data changes, but cannot label a result current
    when an untracked input changed. Analysis-owned alignments track the frames
    their code names, falling back to all frames for dynamic table access.
    """
    from .analysis_inputs import for_analysis, frame_names
    try:
        workspace = for_analysis(workspace, analysis, validate=False)
    except Exception as error:
        return _sha1({"alignment": analysis.get("alignment"), "unavailable": str(error)})
    kind = str(analysis.get("kind") or "")
    if analysis.get("alignment"):
        names = frame_names(workspace, analysis)
    elif kind == "python":
        names = sorted(workspace.table_names())
    else:
        table = str(analysis.get("table") or "").strip()
        names = [table] if table else []
    signatures: dict[str, object] = {}
    for name in names:
        try:
            signatures[name] = workspace._table_signature(name)
        except Exception as error:  # A removed/broken frame makes the old result stale.
            signatures[name] = {"unavailable": str(error)}
    return _sha1(
        {
            "kind": kind,
            "spec": analysis.get("spec") or {},
            "outcome_policy": analysis.get("outcome_policy") or {},
            **({"alignment": analysis["alignment"]} if analysis.get("alignment") else {}),
            "inputs": signatures,
        }
    )


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def bounded_result(
    payload: Mapping[str, object],
    *,
    run_id: str,
    workspace: Workspace,
    analysis: Mapping[str, object],
) -> dict:
    """Project a computed analysis payload onto the durable result contract.

    A python analysis has no verdict of its own — its code returns rows — so its
    declared ``outcome_policy`` supplies the audit meaning: under
    ``exception_rows`` any returned row is a potential exception, otherwise the
    result is informational.
    """
    frame = payload.get("frame") if isinstance(payload.get("frame"), Mapping) else {}
    stats = [
        {"label": str(item.get("label") or ""), "value": str(item.get("value") or "")}
        for item in (payload.get("stats") or [])
        if isinstance(item, Mapping)
    ]
    error = payload.get("error")
    verdict = str(payload.get("verdict") or "") or None
    verdict_text = str(payload.get("verdict_text") or "") or None
    row_count = int(payload.get("total_rows") or 0)
    exception_count = 0 if error else int(payload.get("exception_rows") or 0)
    if not error and analysis.get("kind") == "python":
        policy = str((analysis.get("outcome_policy") or {}).get("mode") or "informational")
        if policy == "exception_rows":
            verdict = "warn" if row_count else "ok"
            verdict_text = (
                f"{counted(row_count, 'potential exception row')} returned."
                if row_count
                else "No potential exception rows returned."
            )
        else:
            verdict = "info"
            verdict_text = f"{counted(row_count, 'result row')} returned."
    population = payload.get("population")
    population = int(population) if isinstance(population, int) else None
    tested = payload.get("tested")
    tested = int(tested) if isinstance(tested, int) else None
    # A rate is meaningless unless what it is a rate *of* travels with it. A
    # python procedure evaluates whatever its code says and cannot report a
    # tested count, so its rate falls back to the frame it declared — which is
    # exactly the comparison that shows a procedure returning its whole
    # population under an exception-counting policy. A procedure that errored
    # measured nothing, and a rate of zero would read as a clean result.
    denominator = None if error else (tested or population)
    record = {
        "run_id": run_id,
        "executed_at": _utcnow(),
        "status": "error" if error else "ok",
        "error": str(error) if error else None,
        "verdict": verdict,
        "verdict_text": verdict_text,
        "row_count": row_count,
        "column_count": len(list((frame or {}).get("columns") or [])),
        "stat_count": len(stats),
        "stats": stats[:MAX_RESULT_STATS],
        # How many rows the procedure flagged, and how many of them the
        # evidence sidecar retained. The retained slice is what an auditor can
        # read back without re-running, and both travel so a truncated sidecar
        # can never be mistaken for the whole.
        "exception_count": exception_count,
        "exception_rows_retained": min(exception_count, EXCEPTION_ROWS),
        # What the flagged count is a count *of*. ``row_count`` is the size of
        # the result — for an analytics test, its aggregate summary frame — and
        # was never a denominator, though it is the only one a reader
        # previously had. ``population`` is the frame the procedure ran
        # against; ``tested`` is how much of it the procedure could evaluate;
        # ``not_tested`` is the difference, which is itself audit-relevant:
        # rows dropped for a null key or an unparseable date are rows no
        # conclusion covers. Any of them may be absent — a procedure that
        # cannot establish its own denominator says so rather than implying one.
        "population": population,
        "tested": tested,
        "not_tested": (
            max(population - tested, 0)
            if population is not None and tested is not None
            else None
        ),
        "exception_rate": (
            round(exception_count / denominator, 4) if denominator else None
        ),
        "exception_rate_of": (
            ("tested" if tested else "population") if denominator else None
        ),
        "input_sha1": analysis_input_sha1(workspace, analysis),
    }
    # Whether the result establishes anything at all. An errored result carries
    # no reason here — ``error`` already says why it concluded nothing, and
    # calling it uninformative as well would say the same thing twice.
    reason = (
        None
        if error
        else uninformative_reason(
            analysis,
            exception_count=exception_count,
            denominator=denominator,
            rate=record["exception_rate"],
        )
    )
    record |= {
        "informative": reason is None,
        "uninformative_reason": reason,
    }
    # Deliberately excludes the denominators above. This hash binds a stored
    # evidence sidecar to the conclusion it supports, and the denominators do
    # not change which rows were flagged — folding them in would invalidate
    # every sidecar already on disk to record something that cannot make the
    # retained rows wrong.
    record["result_sha1"] = _sha1(
        {
            key: record[key]
            for key in (
                "status",
                "verdict",
                "row_count",
                "column_count",
                "stats",
                "exception_count",
                "input_sha1",
            )
        }
    )
    return record


@dataclass(frozen=True)
class AnalysisRun:
    """One local execution: what it concluded, and what it concluded it about.

    The two travel together because they are committed together. Splitting them
    is what would let a recorded conclusion and its supporting rows drift apart.
    """

    result: dict
    evidence: dict | None


def execute_analysis(
    workspace: Workspace, analysis: Mapping[str, object], *, run_id: str
) -> AnalysisRun:
    """Compute one saved analysis locally and return its bounded result.

    Execution goes through ``analysis_payloads.compute_payload``, the same spec-not-data
    recomputation the Analysis tab and dashboard tiles use, so analytics run
    through the analytics registry and Polars code through the guarded local
    sandbox. Nothing leaves the machine.
    """
    # Imported here rather than at module scope: ``analysis_payloads`` reaches back here
    # capability registries, which read this module's classification helpers.
    from . import analysis_payloads

    payload = analysis_payloads.compute_payload(workspace, dict(analysis))
    result = bounded_result(
        payload, run_id=run_id, workspace=workspace, analysis=analysis
    )
    return AnalysisRun(
        result=result,
        evidence=exception_evidence(
            payload, analysis_id=str(analysis.get("id") or ""), result=result
        ),
    )


class EvidenceWriter:
    """Journalled exception-row writes bound to one workspace mutation.

    Both commit paths — the auditor's Run and the workflow's execution executor
    — stage their sidecar inside the guarded callback and resolve it on the way
    out, so the rows and the result they support share a single revision. An
    interrupted commit rolls the rows back instead of leaving evidence behind
    for a conclusion that was never recorded.
    """

    def __init__(self) -> None:
        self._writes: list = []

    def stage(
        self,
        workspace: Workspace,
        analysis_id: str,
        evidence: Mapping[str, object] | None,
    ) -> None:
        path = analysis_evidence_path(workspace.root, analysis_id)
        if evidence is None:
            # A procedure that now flags nothing must not keep the rows from
            # when it did.
            path.unlink(missing_ok=True)
            return
        payload = dict(_plain_json(evidence))
        self._writes.append(prepare_linked_write(workspace, path, payload))
        write_json_atomic(path, payload)

    # Named ``finish`` rather than ``complete``: the executor boundary test
    # rejects the substring ``.complete(`` anywhere in the analysis executors,
    # which is how it proves none of them can reach ``ModelGateway.complete``.
    # That guard is worth more than the nicer verb.
    def finish(self) -> None:
        for write in self._writes:
            complete_linked_write(write)
        self._writes.clear()

    def rollback(self) -> None:
        for write in reversed(self._writes):
            rollback_linked_write(write)
        self._writes.clear()


#: The most rows of a result's aggregate that are kept for a reader. A breakdown
#: past this is folded by the test itself; a frame past it is not an aggregate.
MAX_AGGREGATE_ROWS = 30
#: A group summarising fewer rows than this restates them: its figures are a
#: row's figures. ``adapters.MIN_CATEGORY_REPETITION`` holds a category value set
#: to the same bound, for the same reason.
MIN_AGGREGATE_GROUP_ROWS = 4
#: Column names a test uses for how many source rows one summary row covers.
_COUNT_COLUMNS = (
    "rows", "records", "approvals", "transactions", "dated", "present", "of",
    "count", "n", "len", "total",
)


def bounded_aggregate(frame, *, population: int | None = None) -> dict | None:
    """A result's summary frame, bounded for a model to read.

    The frame is an aggregate, not rows — but a group built from one or two
    rows states those rows' figures. Where the frame says how many rows each
    of its groups covers, a group below ``MIN_AGGREGATE_GROUP_ROWS`` keeps its
    label and count and has its other figures withheld. Where it does not say,
    it counts as an aggregate only when it is that much smaller than the
    population it was computed from. What was withheld is reported, never
    silently dropped.
    """
    import polars as pl  # local: this module is imported by code that avoids Polars

    if frame is None or not isinstance(frame, pl.DataFrame) or frame.is_empty():
        return None
    count = next((c for c in _COUNT_COLUMNS if c in frame.columns and frame.schema[c].is_numeric()), None)
    groups_withheld = 0
    if count is not None:
        small = pl.col(count).cast(pl.Float64, strict=False).fill_null(0) < MIN_AGGREGATE_GROUP_ROWS
        groups_withheld = int(frame.select(small.sum()).item())
        figures = [
            c for c in frame.columns
            if c != count and frame.schema[c].is_numeric()
        ]
        if groups_withheld and figures:
            frame = frame.with_columns(
                [pl.when(small).then(None).otherwise(pl.col(c)).alias(c) for c in figures]
            )
    elif population is not None and frame.height * MIN_AGGREGATE_GROUP_ROWS > population:
        return None
    from .explore import frame_payload

    kept = frame_payload(frame, MAX_AGGREGATE_ROWS)
    return {
        **kept,
        "total_rows": frame.height,
        "rows_withheld": max(frame.height - MAX_AGGREGATE_ROWS, 0),
        "groups_withheld": groups_withheld,
        "count_column": count,
    }


def exception_evidence(
    payload: Mapping[str, object], *, analysis_id: str, result: Mapping[str, object]
) -> dict | None:
    """Project the flagged rows one execution produced into its sidecar record.

    Stamped with the result identity it belongs to, so evidence left behind by
    an interrupted commit is detectably not the evidence for the result the
    definition currently carries.
    """
    frame = payload.get("exceptions")
    flagged = isinstance(frame, Mapping) and bool(int(result.get("exception_count") or 0))
    aggregate = payload.get("aggregate") if isinstance(payload.get("aggregate"), Mapping) else None
    if not flagged and aggregate is None:
        return None
    return {
        "analysis_id": analysis_id,
        "run_id": result.get("run_id"),
        "executed_at": result.get("executed_at"),
        "result_sha1": result.get("result_sha1"),
        "exception_count": int(result.get("exception_count") or 0),
        **({"frame": _plain_json(frame)} if flagged else {}),
        # The result's own summary, bounded. Kept beside the flagged rows and
        # under the same stamp, so it is discarded exactly when they are.
        **({"aggregate": _plain_json(aggregate)} if aggregate is not None else {}),
    }


def read_exception_evidence(workspace: Workspace, analysis: Mapping[str, object]) -> dict | None:
    """Read back the flagged rows the analysis' recorded result concluded about.

    Returns nothing unless the sidecar belongs to the result currently on the
    definition: evidence that outlived its conclusion is not evidence.
    """
    result = analysis.get("last_result")
    if not isinstance(result, Mapping) or not int(result.get("exception_count") or 0):
        return None
    path = analysis_evidence_path(workspace.root, str(analysis.get("id") or ""))
    try:
        stored = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(stored, dict):
        return None
    if stored.get("result_sha1") != result.get("result_sha1"):
        return None
    if not isinstance(stored.get("frame"), Mapping):
        return None
    return stored


def read_result_aggregate(workspace: Workspace, analysis: Mapping[str, object]) -> dict | None:
    """The bounded summary the analysis' recorded result concluded, if kept.

    The same sidecar and the same rule as the flagged rows: an aggregate that
    outlived its result is not this result's.
    """
    result = analysis.get("last_result")
    if not isinstance(result, Mapping) or result.get("status") == "error":
        return None
    path = analysis_evidence_path(workspace.root, str(analysis.get("id") or ""))
    try:
        stored = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(stored, dict) or stored.get("result_sha1") != result.get("result_sha1"):
        return None
    aggregate = stored.get("aggregate")
    return dict(aggregate) if isinstance(aggregate, Mapping) else None


def result_parents(workspace: Workspace, analysis: Mapping) -> list[str]:
    """What a result was computed from: the frames its analysis read.

    Not the analysis itself — its projection carries the result, so a result
    stamped against it would read as stale the moment it was recorded.
    """

    from .analysis_inputs import frame_names, source_refs

    if analysis.get("alignment"):
        return list(source_refs(analysis["alignment"]))
    joins = {str(item.get("name")) for item in workspace.joins}
    return [
        f"join:{name}" if name in joins else f"table:{name}"
        for name in frame_names(workspace, analysis)
    ]


def record_analysis_result(
    workspace: Workspace,
    analysis_id: str,
    result: Mapping[str, object],
    *,
    evidence: Mapping[str, object] | None = None,
) -> dict:
    """Persist one bounded result on its analysis under a revision guard.

    This is the auditor-initiated commit. It deliberately does *not* mark the
    analysis user-edited: executing a procedure exercises its definition, it
    does not take ownership of it, so a workflow-authored analysis an auditor
    ran by hand stays workflow-owned.

    ``evidence`` is the flagged rows this result concluded about. It is written
    as a journalled linked write so the sidecar and the recorded result share
    one workspace revision: an interrupted commit rolls the rows back rather
    than leaving evidence for a conclusion that was never recorded.
    """
    record = dict(_plain_json(result))
    writer = EvidenceWriter()

    def commit(fresh: Workspace) -> dict:
        analysis = next(
            (item for item in fresh.analyses if str(item.get("id")) == analysis_id), None
        )
        if analysis is None:
            raise WorkspaceError("Analysis not found.")
        # Who ran it (framework 1c): the person who pressed Run, or the run
        # unit this was reached from.
        analysis["last_result"] = {
            **record,
            "provenance": artifact_provenance.computed(
                fresh, computation="analysis_execution", derived_from=result_parents(fresh, analysis)
            ),
        }
        writer.stage(fresh, analysis_id, evidence)
        return analysis

    try:
        committed = mutate(workspace, commit)
    except Exception:
        writer.rollback()
        raise
    writer.finish()
    sync_workspace(workspace, committed.workspace)
    return committed.value


@dataclass(frozen=True)
class ExecutedAnalysis:
    """One auditor-initiated execution: what ran, what it concluded, what it saw.

    ``payload`` is the live render-ready computation including result rows; it
    stays in the response to the local browser and is never persisted. ``result``
    is the bounded record that was.
    """

    analysis: dict
    result: dict
    payload: dict


def execute_and_record(workspace: Workspace, analysis_id: str) -> ExecutedAnalysis:
    """Run one saved analysis for the auditor and record what it concluded.

    The computation happens before the guarded commit, so Polars work stays
    outside the workspace write lock — the same ordering the workflow executor
    uses.
    """
    from . import analysis_payloads

    analysis = next(
        (item for item in workspace.analyses if str(item.get("id")) == analysis_id), None
    )
    if analysis is None:
        raise WorkspaceError("Analysis not found.")
    payload = analysis_payloads.compute_payload(workspace, dict(analysis))
    result = bounded_result(
        payload, run_id=manual_run_id(), workspace=workspace, analysis=analysis
    )
    recorded = record_analysis_result(
        workspace,
        analysis_id,
        result,
        evidence=exception_evidence(
            payload, analysis_id=analysis_id, result=result
        ),
    )
    return ExecutedAnalysis(analysis=recorded, result=result, payload=payload)


def summary_basis_digest(workspace: Workspace, *, tables: tuple[str, ...] | None = None) -> str:
    """Fingerprint the result set an analysis summary would be written from.

    A memo is only as current as the conclusions it read. The digest covers
    every saved analysis and the exact result recorded against it, so adding a
    procedure, deleting one, re-running one, or editing a definition (which
    drops its result) all move the digest and mark the memo stale. Definition
    text is deliberately absent: retitling a procedure does not change what the
    analysis found.

    ``tables`` narrows it to one memo's scope (``analysis_memos``): the
    analyses whose frames all rest on those tables. ``None`` is every analysis.
    """
    from .analysis_memos import analyses_in_scope

    return _sha1(
        sorted(
            (
                str(item.get("id") or ""),
                str((item.get("last_result") or {}).get("result_sha1") or ""),
            )
            for item in analyses_in_scope(workspace, tables)
        )
    )


def analysis_result_state(workspace: Workspace, analysis: Mapping[str, object]) -> str:
    """Return ``not_run``, ``current``, or ``stale`` for an analysis result."""
    result = analysis.get("last_result")
    if not isinstance(result, Mapping):
        return "not_run"
    recorded = str(result.get("input_sha1") or "")
    # Results created before this feature remain usable.  Definition edits
    # clear them; all newly executed results receive a full input fingerprint.
    if not recorded:
        return "current"
    return "current" if recorded == analysis_input_sha1(workspace, analysis) else "stale"


def _classification(result: Mapping[str, object] | None) -> str:
    """What the recorded result concluded — never whether it is still current."""
    if result is None:
        return "not_run"
    if result.get("status") == "error":
        return "execution_error"
    verdict = str(result.get("verdict") or "")
    if verdict == "fail":
        return "exception"
    if verdict == "warn":
        return "unusual"
    if verdict == "ok":
        return "clear"
    return "informational"


# Every classification's triage bucket. The Analysis tab's filter pills and the
# summary counts both read this, so a procedure can never sit in one bucket on
# one surface and a different bucket on another. Exception and unusual are
# their own buckets — not merged into one "needs review" bucket — because they
# carry different severity and an auditor triages them separately.
CLASSIFICATION_BUCKETS: dict[str, str] = {
    "exception": "exception",
    "unusual": "unusual",
    "execution_error": "errors",
    "clear": "clear",
    "informational": "informational",
    "not_run": "not_run",
}


def analysis_state(workspace: Workspace, analysis: Mapping[str, object]) -> dict:
    """Return the durable triage meaning and freshness of one saved analysis.

    Two answers, deliberately separate. ``classification`` says what the
    recorded result concluded; ``state`` says whether it still describes the
    current definition and data. The rail, the summary and the detail header
    all read both, so none of them can disagree with another about the same
    record — and none of them has to choose between reporting an exception and
    reporting that it needs a rerun.
    """
    raw_result = analysis.get("last_result")
    result = dict(raw_result) if isinstance(raw_result, Mapping) else None
    state = analysis_result_state(workspace, analysis)
    classification = _classification(result)
    return {
        "state": state,
        "classification": classification,
        "bucket": CLASSIFICATION_BUCKETS[classification],
    }


def analyses_summary_payload(workspace: Workspace) -> dict:
    """Return an engagement-level, data-free view of saved analysis outcomes."""
    # Six buckets that partition the register, plus two counts that cut across
    # it: `stale` and `current` are freshness, and a procedure is counted in
    # exactly one bucket and in exactly one of those.
    counts = {
        "exception": 0,
        "unusual": 0,
        "errors": 0,
        "clear": 0,
        "informational": 0,
        "not_run": 0,
        "stale": 0,
        "current": 0,
    }
    items: list[dict] = []
    for analysis in workspace.analyses:
        raw_result = analysis.get("last_result")
        result = dict(raw_result) if isinstance(raw_result, Mapping) else None
        state = analysis_state(workspace, analysis)
        counts[state["bucket"]] += 1
        if state["state"] in ("stale", "current"):
            counts[state["state"]] += 1
        stats = [
            {"label": str(item.get("label") or ""), "value": str(item.get("value") or "")}
            for item in (result.get("stats") or []) if isinstance(item, Mapping)
        ][:MAX_RESULT_STATS] if result else []
        items.append(
            {
                "analysis_id": str(analysis.get("id") or ""),
                "title": str(analysis.get("title") or "Untitled analysis"),
                "table": analysis.get("table"),
                "kind": str(analysis.get("kind") or ""),
                "source": str(analysis.get("source") or ""),
                "classification": state["classification"],
                "state": state["state"],
                "run_id": result.get("run_id") if result else None,
                "manual": is_manual_run(result.get("run_id")) if result else False,
                "executed_at": result.get("executed_at") if result else None,
                "status": result.get("status") if result else None,
                "verdict": result.get("verdict") if result else None,
                "verdict_text": result.get("verdict_text") if result else None,
                "error": result.get("error") if result else None,
                "row_count": int(result.get("row_count") or 0) if result else 0,
                "stats": stats,
                "result_sha1": result.get("result_sha1") if result else None,
            }
        )
    rank = {
        "exception": 0,
        "unusual": 1,
        "execution_error": 2,
        "not_run": 3,
        "informational": 4,
        "clear": 5,
    }
    # Stable sorts give severity first and the newest result within it.
    items.sort(key=lambda item: str(item.get("executed_at") or ""), reverse=True)
    items.sort(key=lambda item: rank[item["classification"]])
    return {"counts": counts, "items": items}


__all__ = [
    "CLASSIFICATION_BUCKETS",
    "EXCEPTION_ROWS",
    "MANUAL_RUN_PREFIX",
    "MAX_RESULT_STATS",
    "SUMMARY_CLASSES",
    "AnalysisRun",
    "EvidenceWriter",
    "ExecutedAnalysis",
    "analyses_summary_payload",
    "analysis_input_sha1",
    "analysis_result_state",
    "analysis_state",
    "bounded_result",
    "exception_evidence",
    "execute_analysis",
    "execute_and_record",
    "is_manual_run",
    "manual_run_id",
    "read_exception_evidence",
    "read_result_aggregate",
    "bounded_aggregate",
    "record_analysis_result",
    "summary_basis_digest",
]
