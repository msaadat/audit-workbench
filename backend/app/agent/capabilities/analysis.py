"""Exploratory data-analysis capability group.

Owns every outcome of the authoritative analysis graph in
:mod:`agent.workflows.analysis`: ``data.relationships_inferred``,
``data.joins_ready``, ``analysis.definitions_ready``, ``analysis.executed``, and
``analysis.summarized``.

Each capability is declared here: its readiness (existence and structural
usability only), its semantic unit expansion, and the registry key for its
declared context. The dependency edges come from the authoritative graph; this
module never restates them.

Table scope resolution lives here too because every capability in the group is
scoped the same way: explicitly named tables, the tables behind selected UI
artifacts, or a bounded fallback over the eligible workspace tables.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from itertools import combinations

from ... import analysis_memos, analytics
from ...text import counted, verb
from ...analysis_results import analysis_result_state, summary_basis_digest
from ...workspaces import Workspace, WorkspaceError
from .. import joins as join_diagnostics, register as assertion_register
from .. import alignment_catalog, data_map
from ...analysis_inputs import source_refs, saved_input, InputWorkspace
from ..workflow import Capability, Readiness, UnitSpec, semantic_unit_id
from ..workflows import analysis as analysis_workflow
from ..context.adapters import MAX_REFERENCE_TABLE_ROWS

CAPABILITY_IDS: tuple[str, ...] = (
    "data.relationships_inferred",
    "data.join_utility_ready",
    "data.joins_ready",
    "analysis.profiled",
    "analysis.register_ready",
    "analysis.definitions_ready",
    "analysis.inputs_ready",
    "analysis.executed",
    "analysis.summarized",
)

# The register is one run-local artifact over the whole scope, so it takes one
# reference and one unit. Like the relationship evidence beside it, it is
# durable on the run record rather than in the workspace: it is a recomputable
# reading of frames that already exist, not an engagement artifact an auditor
# owns.
ANALYSIS_REGISTER_REF = "analysis_register:current"

# The memo is a single workspace artifact, so it takes exactly one reference.
ANALYSIS_SUMMARY_REF = "analysis_summary:current"

# The bounded fallback: with no explicit target the workflow analyses at most
# this many base tables. Pair-wise relationship diagnosis is quadratic in the
# scope, so the cap is what keeps an unscoped request from turning a large
# workspace into an unbounded Polars sweep.
MAX_SCOPE_TABLES = 6
# A table this small, and dwarfed by the largest beside it, is reference data —
# a policy list, a limit matrix — and does not count against the cap: it costs
# the pair sweep next to nothing, and it is what limit and policy tests read.
# Measured on the expenses pack: seven tables and none named left out
# ``07_policy_limits`` (six rows) in name order, and with it the meal cap and
# the submission deadline two of the planted exceptions are tested against.
REFERENCE_SCOPE_ROWS = MAX_REFERENCE_TABLE_ROWS

# A reference table is a lookup an auditor reads directly — an approval matrix
# of four designations, a status list — not a population a procedure can
# conclude about. One definition turn is spent per frame, so recognising one is
# what stops the turn being spent at all: the validation engagement spent three
# on a four-row approval matrix and got two completeness checks and a sign scan
# reporting "No negatives".
#
# Recognised by two conditions together, because neither alone is sound. An
# absolute floor would call every frame in a small workspace a lookup. A purely
# relative rule would call a 200-row dimension a lookup beside a million-row
# ledger, when 200 rows can carry a real conclusion. A frame is a lookup when it
# is small in itself *and* dwarfed by what it sits beside.
MIN_ANALYSABLE_FRAME_ROWS = 5
LOOKUP_SCALE_RATIO = 10

# Analyses this workflow authored. ``Workspace._apply_provenance`` stamps
# ``created_by="agent"`` for any item carrying an ``agent_run_id``, and a manual
# edit flips it back to ``"user"`` — which is exactly the auditor-edit boundary
# this group honours: user-owned analyses are never regenerated or re-executed
# by the workflow.
AGENT_OWNER = "agent"


# --------------------------------------------------------------------------- #
# Scope resolution (P8.3)
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class TableScope:
    """The resolved table scope shared by every analysis capability."""

    tables: tuple[str, ...]
    joins: tuple[str, ...]
    requested: tuple[str, ...]
    unknown: tuple[str, ...]
    ambiguity: str | None = None

    @property
    def explicit(self) -> bool:
        return bool(self.requested)

    @property
    def targets(self) -> tuple[str, ...]:
        """Every frame an analysis definition may be written against.

        The scoped base tables plus the joins already materialized between two
        of them — analysing the join is the point of having created it.
        """

        return (*self.tables, *self.joins)

    def pairs(self) -> tuple[tuple[str, str], ...]:
        return tuple(combinations(self.tables, 2))


def _requested_names(scope: dict) -> tuple[str, ...]:
    """Explicit table targets from the command or a selected UI artifact."""

    names: list[str] = []
    for value in scope.get("tables") or []:
        text = str(value or "").strip()
        if text:
            names.append(text)
    for value in scope.get("target_refs") or []:
        ref = str(value or "").strip()
        kind, separator, item = ref.partition(":")
        if not separator or kind not in {"table", "join", "analysis"}:
            continue
        if item.strip():
            names.append(f"{kind}:{item.strip()}")
    return tuple(dict.fromkeys(names))


def reference_tables(workspace: Workspace, names: Iterable[str]) -> set[str]:
    """Tables small enough, beside the rest, to read as reference data."""
    sizes: dict[str, int] = {}
    for name in names:
        try:
            rows = workspace.get_profile(name).get("rows")
        except (OSError, WorkspaceError):
            continue
        if isinstance(rows, int):
            sizes[name] = rows
    largest = max(sizes.values(), default=0)
    return {
        name for name, rows in sizes.items()
        if 0 < rows <= REFERENCE_SCOPE_ROWS and rows * LOOKUP_SCALE_RATIO <= largest
    }


def resolve_table_scope(workspace: Workspace, scope: dict) -> TableScope:
    """Resolve explicit targets, selected artifacts, or a bounded fallback.

    Resolution order is deliberate: an explicitly named table wins, a selected
    join or saved analysis contributes the base tables behind it, and only a
    request that names nothing at all falls back to the eligible workspace
    tables. The fallback is bounded and reports its own ambiguity rather than
    silently analysing an arbitrary subset.
    """

    base = {str(item.get("name")): item for item in workspace.tables}
    joins = {str(item.get("name")): item for item in workspace.joins}
    analyses = {str(item.get("id")): item for item in workspace.analyses}

    requested = _requested_names(scope)
    selected: list[str] = []
    unknown: list[str] = []
    for value in requested:
        kind, separator, item = value.partition(":")
        name = item if separator else value
        if not separator or kind == "table":
            if name in base:
                selected.append(name)
                continue
            if name in joins:
                selected.extend(_join_sides(joins, name))
                continue
            unknown.append(name)
        elif kind == "join":
            if name in joins:
                selected.extend(_join_sides(joins, name))
            else:
                unknown.append(value)
        else:  # analysis
            bound = str((analyses.get(name) or {}).get("table") or "")
            if not bound:
                unknown.append(value)
            elif bound in base:
                selected.append(bound)
            elif (analyses.get(name) or {}).get("alignment"):
                selected.extend(ref.split(":", 1)[1] for ref in source_refs(analyses[name]["alignment"]))
            elif bound in joins:
                selected.extend(_join_sides(joins, bound))
            else:
                unknown.append(value)

    ambiguity: str | None = None
    if selected:
        tables = tuple(dict.fromkeys(selected))
    else:
        eligible = tuple(sorted(base))
        reference = reference_tables(workspace, eligible)
        populations = tuple(name for name in eligible if name not in reference)
        chosen = populations[:MAX_SCOPE_TABLES]
        tables = tuple(name for name in eligible if name in reference or name in chosen)
        if len(populations) > MAX_SCOPE_TABLES:
            ambiguity = (
                f"{len(populations)} tables are available and none was named; "
                f"analysing the first {MAX_SCOPE_TABLES} in name order "
                f"({', '.join(chosen)})"
                + (f", with the reference tables {', '.join(sorted(reference))}" if reference else "")
                + ". Name the tables to analyse instead."
            )

    # A join belongs to the scope when every base table it was built from is
    # scoped — which admits a chained join whose sides are themselves joins,
    # where checking the two immediate sides for membership would not.
    scoped = set(tables)
    materialized = tuple(
        name
        for name in sorted(joins)
        if join_diagnostics.frame_lineage(workspace, name) <= scoped
    )
    virtual = () if scope.get("_legacy_analysis") else tuple(r["name"] for r in alignment_catalog.catalog(workspace, tables)["recipes"])
    saved = tuple(a["table"] for a in workspace.analyses if a.get("alignment")
                  and set(source_refs(a["alignment"])) <= {f"table:{t}" for t in tables})
    return TableScope(
        tables=tables,
        joins=tuple(dict.fromkeys((*materialized, *virtual, *saved))),
        requested=requested,
        unknown=tuple(dict.fromkeys(unknown)),
        ambiguity=ambiguity,
    )


def _join_sides(joins: dict[str, dict], name: str) -> list[str]:
    join = joins[name]
    return [str(join.get("left")), str(join.get("right"))]


def pair_join(workspace: Workspace, left: str, right: str) -> dict | None:
    """The existing join that directly connects two tables, if any."""

    sides = {left, right}
    return next(
        (
            join
            for join in workspace.joins
            if {str(join.get("left")), str(join.get("right"))} == sides
        ),
        None,
    )


def uncovered_pairs(
    workspace: Workspace, table_scope: TableScope
) -> tuple[tuple[str, str], ...]:
    """Scoped table pairs the join stage has neither connected nor settled.

    Two pairs look identical to a check that only asks whether a join names
    both tables as its sides, and they are not the same at all. A pair reached
    through a chain is connected — the frame that tests it exists. A pair local
    diagnosis found nothing to join, or the utility gate declined to admit, is
    settled: it has been answered, and asking again returns the same answer
    every time. Counting either as outstanding leaves this capability, and the
    whole analysis chain that depends on it, permanently unsatisfiable on a
    workspace whose analysis has actually finished.
    """

    connected = join_diagnostics.connected_pairs(workspace)
    settled = join_diagnostics.settled_pairs(workspace)
    return tuple(
        pair
        for pair in table_scope.pairs()
        if frozenset(pair) not in connected and frozenset(pair) not in settled
    )


def frame_ref(workspace: Workspace, name: str) -> str:
    """The parent reference for a frame, by what the frame actually is.

    A join and a base table project differently, so a chained join used as a
    fact side must be guarded as ``join:`` — asking for ``table:`` would hash
    a missing entry and guard nothing.
    """

    if any(str(item.get("name")) == name for item in workspace.joins):
        return f"join:{name}"
    return f"table:{name}"


def chain_pairs(
    workspace: Workspace, table_scope: TableScope
) -> tuple[tuple[str, str], ...]:
    """(materialized join, scoped table) pairs that could extend a chain.

    A dimension two hops from the transaction that needs it — an approval limit
    held against the approver's job title — is only reachable once the first
    hop exists, so these pairs come into being *during* the join stage rather
    than at its start. Pairs already connected, and tables the chain already
    contains, are excluded.
    """

    scoped = set(table_scope.tables)
    # One frame per set of base tables. Without this, invoice+PO+staff is built
    # once from the invoice-PO join and again from the invoice-staff join —
    # different frames, different names, identical content — and every one of
    # them then costs a model call to analyse.
    claimed = {
        join_diagnostics.frame_lineage(workspace, name)
        for name in workspace.table_names()
    }
    pairs = []
    for chain in join_diagnostics.chain_fact_frames(workspace):
        lineage = join_diagnostics.frame_lineage(workspace, chain)
        if not lineage <= scoped:
            continue
        for table in table_scope.tables:
            if table in lineage:
                continue
            if pair_join(workspace, chain, table) is not None:
                continue
            combined = lineage | {table}
            if combined in claimed:
                continue
            if not join_diagnostics.chain_extends_reach(workspace, lineage, table):
                continue
            claimed.add(combined)
            pairs.append((chain, table))
    return tuple(pairs)


def input_view(workspace, table_scope):
    missing = set(table_scope.targets) - set(workspace.table_names())
    if not missing:
        return workspace
    saved = [saved_input(workspace, name) for name in missing]
    if all(saved):
        return InputWorkspace(workspace, saved, validated=True)
    return alignment_catalog.view(workspace, table_scope.tables)


def definable_targets(
    workspace: Workspace, table_scope: TableScope
) -> tuple[str, ...]:
    """Scoped frames worth spending a model turn on.

    One definition turn is made per frame, so a frame that cannot carry a
    population conclusion costs a call and returns procedures that restate a
    reference table. The validation engagement spent three turns on a four-row
    approval matrix and got a completeness check, a second completeness check,
    and a sign scan reporting "No negatives".

    Only the frame's own size decides this. Join depth deliberately does not:
    the single most valuable procedure in that engagement — the approval-limit
    breach — came from a three-way join of requisitions, the approval matrix and
    staff, and a depth cap would have removed exactly it.

    A frame whose size cannot be established stays eligible. Pruning on absent
    information would silently narrow the analysis rather than bound it.

    Two guards keep this from becoming a way to analyse nothing. A scope the
    auditor named explicitly is never pruned — asking for a frame is the answer
    to whether it is worth analysing. And a scope where every frame is small is
    a small workspace, not an empty one: the rule discriminates between frames,
    so it cannot decide the whole engagement.
    """
    workspace = input_view(workspace, table_scope)
    if table_scope.explicit:
        return table_scope.targets
    sizes: dict[str, int] = {}
    for name in table_scope.targets:
        try:
            recipe = getattr(workspace, "_input_recipes", {}).get(name)
            rows = (workspace.get_frame(recipe["root"]).height if recipe
                    else workspace.get_profile(name).get("rows"))
        except (OSError, WorkspaceError):
            continue
        if isinstance(rows, int):
            sizes[name] = rows
    largest = max(sizes.values(), default=0)
    eligible = tuple(
        name
        for name in table_scope.targets
        if not (
            0 < sizes.get(name, 0) < MIN_ANALYSABLE_FRAME_ROWS
            and sizes[name] * LOOKUP_SCALE_RATIO <= largest
        )
    )
    return eligible if eligible else table_scope.targets


def agent_analyses(workspace: Workspace, table_scope: TableScope) -> list[dict]:
    """Workflow-authored analyses bound to a frame in scope.

    A manually edited analysis is user-owned (``created_by`` is flipped by
    ``Workspace.update_analysis``) and is deliberately excluded: the workflow
    neither regenerates nor re-executes an analysis the auditor took over.
    """

    targets = set(table_scope.targets)
    return [
        item
        for item in workspace.analyses
        if item.get("created_by") == AGENT_OWNER
        and str(item.get("table") or "") in targets
        and not (
            item.get("kind") == "analytics"
            and analytics.canonical_test_id(
                (item.get("spec") or {}).get("test")
            )
            in analysis_workflow.EXCLUDED_ANALYTICS_TEST_IDS
            # The exclusion is about what a model may propose. The profile's
            # descriptive analyses are the workflow's own, written from the
            # data map, and are executed like everything else it saved.
            and not data_map.is_profile(item)
        )
    ]


# --------------------------------------------------------------------------- #
# analysis.profiled
# --------------------------------------------------------------------------- #
ANALYSIS_PROFILE_UNIT = "analysis_profile"


def planned_profile(workspace: Workspace, table_scope: TableScope) -> list[dict]:
    """The profile definitions the data map calls for in this scope."""
    if not table_scope.tables:
        return []
    mapping = data_map.build_data_map(workspace, table_scope.tables)
    return data_map.profile_definitions(workspace, mapping)


def missing_profile(workspace: Workspace, table_scope: TableScope) -> list[dict]:
    present = {str(item.get("semantic_id") or "") for item in workspace.analyses}
    return [item for item in planned_profile(workspace, table_scope) if item["semantic_id"] not in present]


def _profiled_ready(workspace: Workspace, scope: dict) -> Readiness:
    table_scope = resolve_table_scope(workspace, scope)
    blocked = _no_tables(table_scope)
    if blocked is not None:
        return blocked
    planned = planned_profile(workspace, table_scope)
    present = {str(item.get("semantic_id") or "") for item in workspace.analyses}
    missing = [item for item in planned if item["semantic_id"] not in present]
    details = {"planned": len(planned), "saved": len(planned) - len(missing)}
    if not missing:
        return Readiness("satisfied", details=details)
    return Readiness(
        "missing",
        (f"{counted(len(missing), 'profile analysis', 'profile analyses')} not yet saved",),
        details=details,
    )


def _profile_units(workspace: Workspace, scope: dict) -> list[UnitSpec]:
    table_scope = resolve_table_scope(workspace, scope)
    if not (_forced(scope) or missing_profile(workspace, table_scope)):
        return []
    return [
        UnitSpec(
            semantic_unit_id(ANALYSIS_PROFILE_UNIT),
            ANALYSIS_PROFILE_UNIT,
            "Profile the population",
            tuple(frame_ref(workspace, name) for name in table_scope.tables),
            {"tables": list(table_scope.tables)},
        )
    ]


def _analysis_profiled() -> Capability:
    return Capability(
        "analysis.profiled",
        "analysis_profile",
        "Population profile",
        "analysis_profile",
        analysis_workflow.dependencies("analysis.profiled"),
        _profiled_ready,
        _profile_units,
        context=None,
        invalidate_on=("tables",),
        produces=("analysis",),
        accepts_refs=("table",),
    )


def unanswered_frames(
    workspace: Workspace, table_scope: TableScope
) -> tuple[str, ...]:
    """Scoped frames that neither carry an analysis nor were settled without one.

    Both stages that write analyses are phrased against this: a frame is
    answered when something was saved against it, *or* when the definition
    stage looked at it and recorded that nothing belongs there. Without the
    second half a deliberate emptiness is indistinguishable from an untouched
    frame, and the whole analysis chain reports itself unfinished forever —
    the reading turn is re-billed on every run and the summary can never be
    reached on its own. :func:`register.settle_frame` writes that record and
    the frame's content signature reopens it when the data changes.
    """
    defined = {
        str(item.get("table") or "") for item in agent_analyses(workspace, table_scope)
    }
    settled = assertion_register.settled_frames(input_view(workspace, table_scope))
    return tuple(
        target
        for target in definable_targets(workspace, table_scope)
        if target not in defined and target not in settled
    )


def _forced(scope: dict) -> bool:
    return str(scope.get("generation_mode") or "") == "force"


def _no_tables(table_scope: TableScope) -> Readiness | None:
    if table_scope.unknown:
        return Readiness(
            "blocked",
            tuple(f"'{name}' is not an imported table" for name in table_scope.unknown),
        )
    if not table_scope.tables:
        return Readiness("blocked", ("no imported tables are available",))
    return None


# --------------------------------------------------------------------------- #
# data.relationships_inferred (P8.4)
# --------------------------------------------------------------------------- #
def _relationships_ready(workspace: Workspace, scope: dict) -> Readiness:
    table_scope = resolve_table_scope(workspace, scope)
    blocked = _no_tables(table_scope)
    if blocked is not None:
        return blocked
    if len(table_scope.tables) < 2:
        return Readiness(
            "satisfied",
            details={"tables": len(table_scope.tables), "pairs": 0},
        )
    pending = (uncovered_pairs(workspace, table_scope) if scope.get("_legacy_analysis")
               else alignment_catalog.pending_pairs(workspace, table_scope.pairs()))
    details = {
        "tables": len(table_scope.tables),
        "pairs": len(table_scope.pairs()),
        "undiagnosed_pairs": len(pending),
    }
    if not pending:
        # EDA has diagnosed every pair at these source signatures. Audit's
        # legacy mode instead uses its durable-join/declined-pair coverage.
        return Readiness("satisfied", details=details)
    return Readiness(
        "missing",
        (f"{counted(len(pending), 'table pair')} {verb(len(pending), 'has', 'have')} no established relationship",),
        details=details,
    )


def _relationship_units(workspace: Workspace, scope: dict) -> list[UnitSpec]:
    table_scope = resolve_table_scope(workspace, scope)
    pairs = (
        table_scope.pairs()
        if _forced(scope)
        else uncovered_pairs(workspace, table_scope)
    )
    return [
        UnitSpec(
            semantic_unit_id("relationship", left, right),
            "relationship_inference",
            f"Diagnose {left} ↔ {right}",
            (frame_ref(workspace, left), frame_ref(workspace, right)),
            {"left": left, "right": right},
        )
        for left, right in pairs
    ]


def _data_relationships_inferred() -> Capability:
    return Capability(
        "data.relationships_inferred",
        "relationships",
        "Table relationships",
        "relationship_inference",
        analysis_workflow.dependencies("data.relationships_inferred"),
        _relationships_ready,
        _relationship_units,
        # Deterministic local diagnostics only: no declared context because no
        # model ever sees this capability's inputs or produces its facts.
        context=None,
        invalidate_on=("tables",),
    
        produces=("table",),
        accepts_refs=("table",),
    )


# --------------------------------------------------------------------------- #
# data.join_utility_ready
# --------------------------------------------------------------------------- #
def _join_utility_ready(workspace: Workspace, scope: dict) -> Readiness:
    table_scope = resolve_table_scope(workspace, scope)
    if len(table_scope.tables) < 2:
        return Readiness("satisfied", details={"candidates": 0})
    # This is run-local intermediate work. It deliberately remains missing
    # while any direct table pair is unjoined so every fresh run gets an
    # identity-persisted utility decision before it can mutate the workspace.
    pending = uncovered_pairs(workspace, table_scope)
    return (
        Readiness("satisfied", details={"candidates": 0})
        if not pending
        else Readiness("missing", (f"{counted(len(pending), 'table pair')} {verb(len(pending))} join-utility selection",), details={"pairs": len(pending)})
    )


def _join_utility_units(workspace: Workspace, scope: dict) -> list[UnitSpec]:
    table_scope = resolve_table_scope(workspace, scope)
    pending = uncovered_pairs(workspace, table_scope)
    if not pending:
        return []
    return [UnitSpec(
        semantic_unit_id("join_utility", *table_scope.tables), "join_utility",
        "Select audit-useful joins", tuple(f"table:{name}" for name in table_scope.tables),
        {"pairs": [list(pair) for pair in pending]},
    )]


def _data_join_utility_ready() -> Capability:
    return Capability(
        "data.join_utility_ready", "join_utility", "Join utility selection",
        "join_utility", analysis_workflow.dependencies("data.join_utility_ready"),
        _join_utility_ready, _join_utility_units, context="analysis.join_utility",
        invalidate_on=("tables",),
    
        produces=("table",),
        accepts_refs=("table",),
    )


# --------------------------------------------------------------------------- #
# data.joins_ready (P8.5)
# --------------------------------------------------------------------------- #
def _joins_ready(workspace: Workspace, scope: dict) -> Readiness:
    table_scope = resolve_table_scope(workspace, scope)
    blocked = _no_tables(table_scope)
    if blocked is not None:
        return blocked
    if len(table_scope.tables) < 2:
        return Readiness("satisfied", details={"joins": len(table_scope.joins)})
    pending = uncovered_pairs(workspace, table_scope)
    details = {
        "joins": len(table_scope.joins),
        "pairs": len(table_scope.pairs()),
        "unmaterialized_pairs": len(pending),
    }
    if not pending:
        return Readiness("satisfied", details=details)
    return Readiness(
        "missing",
        (f"{counted(len(pending), 'scoped table pair')} {verb(len(pending), 'is', 'are')} not joined",),
        details=details,
    )


def _join_units(workspace: Workspace, scope: dict) -> list[UnitSpec]:
    table_scope = resolve_table_scope(workspace, scope)
    pairs = list(
        table_scope.pairs()
        if _forced(scope)
        else uncovered_pairs(workspace, table_scope)
    )
    # Chain pairs exist only once a first hop has been materialized, so this
    # expansion yields more units each time the stage re-expands. Readiness
    # stays on the base pairs: a chain that finds no strong evidence is a
    # relationship that is not there, not an unfinished stage.
    pairs.extend(chain_pairs(workspace, table_scope))
    return [
        UnitSpec(
            semantic_unit_id("join", left, right),
            "join_materialization",
            f"Join {left} → {right}",
            (frame_ref(workspace, left), frame_ref(workspace, right)),
            {"left": left, "right": right},
        )
        for left, right in pairs
    ]


def _data_joins_ready() -> Capability:
    return Capability(
        "data.joins_ready",
        "joins",
        "Materialized joins",
        "join_materialization",
        analysis_workflow.dependencies("data.joins_ready"),
        _joins_ready,
        _join_units,
        context=None,
        invalidate_on=("tables",),
    
        produces=("table",),
        accepts_refs=("table",),
    )


def _inputs_ready(workspace: Workspace, scope: dict) -> Readiness:
    from ...analysis_inputs import validate_input
    errors = []
    items = agent_analyses(workspace, resolve_table_scope(workspace, scope))
    for item in items:
        if item.get("alignment"):
            try:
                validate_input(workspace, item["alignment"])
            except (ValueError, WorkspaceError) as error:
                errors.append(f"{item['id']}: {error}")
    return Readiness("missing" if errors else "satisfied", tuple(errors))


def _input_units(workspace: Workspace, scope: dict) -> list[UnitSpec]:
    return [UnitSpec(semantic_unit_id("analysis_input", a["id"]), "analysis_input",
        f"Prepare input — {a.get('title') or a['id']}", (f"analysis:{a['id']}",),
        {"analysis_id": a["id"]})
        for a in agent_analyses(workspace, resolve_table_scope(workspace, scope))
        if a.get("alignment") and (_forced(scope) or analysis_result_state(workspace, a) != "current")]


def _analysis_inputs_ready() -> Capability:
    return Capability("analysis.inputs_ready", "analysis_inputs", "Prepare accepted analysis inputs",
        "analysis_input", analysis_workflow.dependencies("analysis.inputs_ready"),
        _inputs_ready, _input_units, context=None, invalidate_on=("analyses", "tables", "joins"),
        produces=("analysis",), accepts_refs=("table",))


# --------------------------------------------------------------------------- #
# analysis.register_ready (E4)
# --------------------------------------------------------------------------- #
def _register_ready(workspace: Workspace, scope: dict) -> Readiness:
    """Settled once the frames in scope already carry the analyses it writes.

    The register is where this graph now spends its one cross-cutting turn, so
    the rule that used to keep ``analysis_execution`` free of model turns has to
    live here rather than on the definition stage: with every scoped frame
    already analysed there is nothing for a reading to settle, and "bring the
    saved analyses up to date" must stay a request that bills nothing.

    A frame that is neither analysed nor settled without an analysis is the
    whole trigger. That is true of a fresh engagement, and of one where a new
    table or join has appeared since — which is exactly when the register
    should be read again. It is deliberately not true of a frame the definition
    stage already looked at and left empty on purpose: that emptiness is this
    graph's answer for the frame, and reading it as outstanding is what made a
    finished engagement re-spend the reading turn on every subsequent run.
    """
    table_scope = resolve_table_scope(workspace, scope)
    blocked = _no_tables(table_scope)
    if blocked is not None:
        return blocked
    defined = {
        str(item.get("table") or "") for item in agent_analyses(workspace, table_scope)
    }
    targets = definable_targets(workspace, table_scope)
    settled = assertion_register.settled_frames(input_view(workspace, table_scope))
    missing = unanswered_frames(workspace, table_scope)
    details = {
        "frames": len(targets),
        "defined": len(defined),
        # Frames answered by being left empty. Reported so a scope that looks
        # under-analysed is visibly decided rather than silently skipped.
        "settled": len([name for name in targets if name in settled]),
    }
    if not missing:
        return Readiness("satisfied", details=details)
    return Readiness(
        "missing",
        (
            f"{counted(len(missing), 'scoped frame')} "
            f"{verb(len(missing), 'has', 'have')} no analysis",
        ),
        details=details,
    )


def _register_units(workspace: Workspace, scope: dict) -> list[UnitSpec]:
    """Two units: read the map, then write down what the register decided.

    Neither is per frame — reading every frame at once is the whole point, and
    the commit is one transaction because the register is one decision. They are
    separate units so that a reading turn which fails after its repair attempt
    settles on its own without taking the deterministic floor down with it: the
    commit unit then finds no persisted register, builds the default one from
    the sweep, and writes that.

    The order is the sequential barrier's, which runs a capability's units in
    sorted unit-ID order — and ``analysis_reading`` sorts before
    ``analysis_register``. ``test_the_reading_unit_is_ordered_before_the_commit``
    holds that, since the names alone do not make the dependency obvious.
    """
    table_scope = resolve_table_scope(workspace, scope)
    targets = definable_targets(workspace, table_scope)
    if not targets:
        return []
    # Neither unit id names the frames it covers. A stage re-expands as joins
    # land, so an id derived from the frame list becomes a *different* unit the
    # moment a join is materialized — and the old one has already run. Measured
    # directly: a two-table scope billed the reading turn twice, once before its
    # join existed and once after. The register is the whole scope by
    # definition, so like the memo beside it there is exactly one of each, named
    # once. ``payload`` still carries the frames, which is what re-expansion
    # legitimately updates.
    return [
        UnitSpec(
            semantic_unit_id("analysis_reading"),
            "analysis_reading",
            "Read the whole map",
            (ANALYSIS_REGISTER_REF,),
            {"frames": list(targets)},
        ),
        UnitSpec(
            semantic_unit_id("analysis_register"),
            "analysis_register",
            "Record the assertion register",
            (ANALYSIS_REGISTER_REF,),
            {"frames": list(targets)},
        ),
    ]


def _analysis_register_ready() -> Capability:
    return Capability(
        "analysis.register_ready",
        "analysis_register",
        "Assertion register",
        "analysis_register",
        analysis_workflow.dependencies("analysis.register_ready"),
        _register_ready,
        _register_units,
        context="analysis.reading",
        invalidate_on=("tables", "joins"),
    
        produces=("analysis",),
        accepts_refs=("table",),
    )


# --------------------------------------------------------------------------- #
# analysis.definitions_ready (P8.7 / P8.8)
# --------------------------------------------------------------------------- #
def _definitions_ready(workspace: Workspace, scope: dict) -> Readiness:
    table_scope = resolve_table_scope(workspace, scope)
    blocked = _no_tables(table_scope)
    if blocked is not None:
        return blocked
    defined = {
        str(item.get("table") or "") for item in agent_analyses(workspace, table_scope)
    }
    targets = definable_targets(workspace, table_scope)
    settled = assertion_register.settled_frames(input_view(workspace, table_scope))
    # A frame this stage already decided to leave empty is answered, exactly as
    # one carrying a definition is. Counting it as missing would hold the
    # capability short of satisfied forever and block execution and the summary
    # behind it — see :func:`unanswered_frames`.
    missing = unanswered_frames(workspace, table_scope)
    details = {
        "targets": len(targets),
        "defined": len(defined),
        "settled": len([name for name in targets if name in settled]),
        # Frames in scope that no definition turn will be spent on. Reported so
        # a narrowed stage is visible rather than looking like full coverage.
        "skipped": len(table_scope.targets) - len(targets),
    }
    if not missing:
        return Readiness("satisfied", details=details)
    return Readiness(
        "missing",
        (f"{counted(len(missing), 'scoped frame')} {verb(len(missing), 'has', 'have')} no analysis definition",),
        details=details,
    )


def input_parent_refs(workspace, table_scope, name):
    if name in workspace.table_names():
        return (frame_ref(workspace, name),)
    recipe = (alignment_catalog.recipe_for(workspace, table_scope.tables, name)
              or saved_input(workspace, name))
    return source_refs(recipe) if recipe else (frame_ref(workspace, name),)


ANALYSIS_AUTHORING_UNIT = "analysis_authoring"


def _definition_units(workspace: Workspace, scope: dict) -> list[UnitSpec]:
    """One unit: the authoring turn writes every frame's work at once.

    Whether the stage runs at all is readiness's question (an unanswered frame);
    which work items are still unwritten is the register's, and the binder's. The
    unit id names no frame, for the reason the register's does not: a stage
    re-expands as joins land, and an id derived from a frame list would become
    a second, already-billed unit the moment one did.
    """
    table_scope = resolve_table_scope(workspace, scope)
    targets = definable_targets(workspace, table_scope)
    if not targets:
        return []
    return [
        UnitSpec(
            semantic_unit_id(ANALYSIS_AUTHORING_UNIT),
            ANALYSIS_AUTHORING_UNIT,
            "Write the authored analyses",
            (ANALYSIS_REGISTER_REF,),
            {"frames": list(targets)},
        )
    ]


def _analysis_definitions_ready() -> Capability:
    return Capability(
        "analysis.definitions_ready",
        "analysis_definitions",
        "Analysis definitions",
        "analysis_definition",
        analysis_workflow.dependencies("analysis.definitions_ready"),
        _definitions_ready,
        _definition_units,
        context="analysis.definitions",
        invalidate_on=("tables", "joins"),
    
        produces=("analysis",),
        accepts_refs=("table",),
    )


# --------------------------------------------------------------------------- #
# analysis.executed (P8.9)
# --------------------------------------------------------------------------- #
def _executed_ready(workspace: Workspace, scope: dict) -> Readiness:
    table_scope = resolve_table_scope(workspace, scope)
    blocked = _no_tables(table_scope)
    if blocked is not None:
        return blocked
    items = agent_analyses(workspace, table_scope)
    if not items:
        return Readiness(
            "missing",
            ("no analysis definitions exist for the requested scope",),
            details={"definitions": 0, "executed": 0},
        )
    executed = [
        item for item in items if analysis_result_state(workspace, item) == "current"
    ]
    details = {"definitions": len(items), "executed": len(executed)}
    if len(executed) == len(items):
        return Readiness("satisfied", details=details)
    return Readiness(
        "missing",
        (f"{counted(len(items) - len(executed), 'analysis definition')} {verb(len(items) - len(executed), 'has', 'have')} no result",),
        details=details,
    )


def _execution_units(workspace: Workspace, scope: dict) -> list[UnitSpec]:
    forced = _forced(scope)
    table_scope = resolve_table_scope(workspace, scope)
    return [
        UnitSpec(
            semantic_unit_id("analysis_run", str(item["id"])),
            "analysis_execution",
            f"Run analysis — {item.get('title') or item['id']}",
            (f"analysis:{item['id']}",),
            {"analysis_id": str(item["id"]), "table": item.get("table")},
        )
        for item in agent_analyses(workspace, table_scope)
        if forced or analysis_result_state(workspace, item) != "current"
    ]


def _analysis_executed() -> Capability:
    return Capability(
        "analysis.executed",
        "analysis_execution",
        "Analysis results",
        "analysis_execution",
        analysis_workflow.dependencies("analysis.executed"),
        _executed_ready,
        _execution_units,
        context=None,
        invalidate_on=("analyses",),
    
        produces=("analysis",),
        accepts_refs=("table",),
    )


# --------------------------------------------------------------------------- #
# analysis.summarized
# --------------------------------------------------------------------------- #
# A memo covers a scope of tables, and an engagement may hold several
# (``app/analysis_memos``). A run that names its tables writes the memo for
# exactly those; a run that names none, or every one, writes the default memo,
# which covers every saved analysis — not only the workflow's own, because a
# procedure the auditor wrote by hand is part of what the EDA found. Within a
# scope the same holds: every analysis resting on those tables, whoever wrote it.
def memo_scope(workspace: Workspace, scope: dict) -> tuple[str, ...] | None:
    """The tables of the memo a run writes: its explicit ones, else none."""

    if not _requested_names(scope):
        return None
    return analysis_memos.scope_of(workspace, resolve_table_scope(workspace, scope).tables)


def _summarized_ready(workspace: Workspace, scope: dict) -> Readiness:
    table_scope = resolve_table_scope(workspace, scope)
    blocked = _no_tables(table_scope)
    if blocked is not None:
        return blocked
    tables = memo_scope(workspace, scope)
    memo_id = analysis_memos.memo_id(tables)
    in_scope = analysis_memos.analyses_in_scope(workspace, tables)
    executed = [
        item
        for item in in_scope
        if analysis_result_state(workspace, item) == "current"
    ]
    details = {
        "memo": memo_id,
        "tables": list(tables or ()),
        "analyses": len(in_scope),
        "executed": len(executed),
    }
    if not executed:
        return Readiness(
            "missing",
            ("no executed analysis has a current result to summarize",),
            details=details,
        )
    memo = analysis_memos.get(workspace, memo_id) or {}
    if not str(memo.get("markdown") or "").strip():
        return Readiness("missing", ("no analysis summary has been written",), details=details)
    if str(memo.get("basis_sha1") or "") != summary_basis_digest(workspace, tables=tables):
        # Results moved after the memo was written, so its prose describes a
        # state that no longer holds. Nothing is wrong with the memo; it is
        # simply out of date, which is a missing outcome rather than a failure.
        return Readiness(
            "missing",
            ("the analysis summary predates the current results",),
            details=details,
        )
    return Readiness("satisfied", details=details)


def _summary_units(workspace: Workspace, scope: dict) -> list[UnitSpec]:
    # Exactly one unit: the memo reads across every frame in its scope at once,
    # which is the whole reason it can say anything a per-procedure card cannot.
    # The default memo's unit keeps the id and payload it always had, so a
    # proposal sidecar written before there were several still resumes.
    tables = memo_scope(workspace, scope)
    memo_id = analysis_memos.memo_id(tables)
    if tables is None:
        return [
            UnitSpec(
                semantic_unit_id("analysis_summary"),
                "analysis_summary",
                "Summarize the analysis",
                (ANALYSIS_SUMMARY_REF,),
                {},
            )
        ]
    return [
        UnitSpec(
            semantic_unit_id("analysis_summary", memo_id),
            "analysis_summary",
            f"Summarize the analysis of {', '.join(tables)}",
            (analysis_memos.ref(memo_id),),
            {"memo_id": memo_id, "tables": list(tables)},
        )
    ]


def _analysis_summarized() -> Capability:
    return Capability(
        "analysis.summarized",
        "analysis_summary",
        "Analysis summary",
        "analysis_summary",
        analysis_workflow.dependencies("analysis.summarized"),
        _summarized_ready,
        _summary_units,
        context="analysis.summary",
        invalidate_on=("analyses",),
    
        produces=("analysis",),
        accepts_refs=("table",),
    )


# Declared auditor-judgment checkpoints for this group, resolved to concrete
# blocking handlers by the composition (which owns the live run and runtime).
# Scope ambiguity is a question only the auditor can settle, and it must be
# settled before any capability fans out against a guessed scope. It is declared
# on both fan-out boundaries — the first capability, and the one that spends a
# model turn per frame — because a run may reuse the first; the handler itself is
# idempotent and asks at most once.
ANALYSIS_SCOPE_CHECKPOINT = "analysis_scope"
STAGE_CHECKPOINTS: dict[str, str] = {
    "data.relationships_inferred": ANALYSIS_SCOPE_CHECKPOINT,
    # The register reads every frame in scope at once and settles what the run
    # will test, so it is now the boundary a guessed scope does the most damage
    # at. Definitions keeps its declaration because a run may reuse the
    # register; the handler is idempotent and asks at most once.
    "analysis.register_ready": ANALYSIS_SCOPE_CHECKPOINT,
    "analysis.definitions_ready": ANALYSIS_SCOPE_CHECKPOINT,
}


_BUILDERS = {
    "data.relationships_inferred": _data_relationships_inferred,
    "data.join_utility_ready": _data_join_utility_ready,
    "data.joins_ready": _data_joins_ready,
    "analysis.profiled": _analysis_profiled,
    "analysis.register_ready": _analysis_register_ready,
    "analysis.definitions_ready": _analysis_definitions_ready,
    "analysis.inputs_ready": _analysis_inputs_ready,
    "analysis.executed": _analysis_executed,
    "analysis.summarized": _analysis_summarized,
}


def capabilities() -> tuple[Capability, ...]:
    """Return this group's capability declarations in authoritative order."""

    return tuple(_BUILDERS[capability_id]() for capability_id in CAPABILITY_IDS)


__all__ = [
    "AGENT_OWNER",
    "ANALYSIS_REGISTER_REF",
    "ANALYSIS_SCOPE_CHECKPOINT",
    "ANALYSIS_SUMMARY_REF",
    "memo_scope",
    "definable_targets",
    "STAGE_CHECKPOINTS",
    "CAPABILITY_IDS",
    "MAX_SCOPE_TABLES",
    "REFERENCE_SCOPE_ROWS",
    "reference_tables",
    "TableScope",
    "agent_analyses",
    "capabilities",
    "pair_join",
    "resolve_table_scope",
    "uncovered_pairs",
]
