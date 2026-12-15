"""Domain-neutral golden behavior for the workflow scheduler extraction.

The synthetic catalog workflow deliberately has no audit imports or workspace
fixture.  Phase 6 can run these tests against the extracted runtime scheduler
while the production audit workflow remains on the current runner.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, replace

from app.agent import workflow
from app.agent.runtime.workflow_runner import (
    CapabilityExecution,
    CapabilityExecutionRegistry,
    DeterministicUnitResult,
    FinishProjection,
    WorkflowRunner,
)


SOURCES_READY = "catalog.sources_ready"
RECORDS_READY = "catalog.records_ready"
PREVIEW_READY = "catalog.preview_ready"
INDEX_READY = "catalog.index_ready"
PUBLISHED = "catalog.published"


@dataclass(frozen=True)
class SyntheticCatalog:
    ready_outcomes: frozenset[str]
    stale_outcomes: frozenset[str] = frozenset()
    records: tuple[tuple[str, int], ...] = (
        ("alpha", 10),
        ("beta", 20),
        ("gamma", 30),
    )


class SyntheticRuntime:
    def __init__(self, run: dict):
        self.run = run
        self.events: list[tuple[str, dict]] = []
        self.activities: list[dict] = []
        self.saves = 0
        self.clock = 0

    def save(self) -> None:
        self.saves += 1

    def emit(self, type_: str, data: dict) -> None:
        self.events.append((type_, data))

    def utcnow(self) -> str:
        self.clock += 1
        return f"2026-07-22T10:00:{self.clock:02d}Z"

    def mark_started(self) -> str:
        self.run["started"] = self.utcnow()
        return self.run["started"]

    def mark_finished(self) -> str:
        self.run["finished"] = self.utcnow()
        return self.run["finished"]

    def set_status(self, status: str) -> None:
        self.run["status"] = status

    def set_activity(self, phase: str, label: str, **fields) -> None:
        activity = {"phase": phase, "label": label, **fields}
        self.run["activity"] = activity
        self.activities.append(activity)

    def checkpoint(self, **_kwargs) -> None:
        return None


def _readiness(outcome: str):
    def assess(catalog: SyntheticCatalog, _scope: dict) -> workflow.Readiness:
        if outcome in catalog.ready_outcomes:
            return workflow.Readiness(
                "satisfied",
                details={"artifact_ref": f"synthetic:{outcome}"},
            )
        if outcome in catalog.stale_outcomes:
            return workflow.Readiness(
                "stale",
                reasons=("legacy source hash changed",),
                details={"artifact_ref": f"synthetic:{outcome}"},
            )
        return workflow.Readiness("missing", reasons=(f"{outcome} is absent",))

    return assess


def _single_unit(unit_id: str, kind: str, title: str, input_payload: object):
    def expand(_catalog: SyntheticCatalog, _scope: dict) -> list[workflow.UnitSpec]:
        return [
            workflow.UnitSpec(
                id=unit_id,
                kind=kind,
                title=title,
                input_payload=input_payload,
            )
        ]

    return expand


def synthetic_registry() -> workflow.CapabilityRegistry:
    """Build a small non-audit DAG with fan-out and parallel branches."""
    registry = workflow.CapabilityRegistry()
    registry.register(
        workflow.Capability(
            id=SOURCES_READY,
            stage_id="stage:catalog-sources",
            title="Discover catalog sources",
            worker_kind="synthetic.discover_sources",
            depends_on=(),
            readiness=_readiness(SOURCES_READY),
            expand_units=_single_unit(
                "source:catalog",
                "catalog_source",
                "Discover the catalog source",
                {"source": "catalog"},
            ),
        )
    )

    def record_units(
        catalog: SyntheticCatalog,
        _scope: dict,
    ) -> list[workflow.UnitSpec]:
        return [
            workflow.UnitSpec(
                id=workflow.semantic_unit_id("catalog-record", record_id),
                kind="catalog_record",
                title=f"Normalize {record_id}",
                parent_refs=("source:catalog",),
                input_payload={"record_id": record_id, "value": value},
            )
            for record_id, value in sorted(catalog.records)
        ]

    registry.register(
        workflow.Capability(
            id=RECORDS_READY,
            stage_id="stage:catalog-records",
            title="Normalize catalog records",
            worker_kind="synthetic.normalize_record",
            depends_on=(SOURCES_READY,),
            readiness=_readiness(RECORDS_READY),
            expand_units=record_units,
        )
    )
    record_refs = (
        "catalog-record:alpha",
        "catalog-record:beta",
        "catalog-record:gamma",
    )
    registry.register(
        workflow.Capability(
            id=PREVIEW_READY,
            stage_id="stage:catalog-preview",
            title="Render catalog preview",
            worker_kind="synthetic.render_preview",
            depends_on=(RECORDS_READY,),
            readiness=_readiness(PREVIEW_READY),
            expand_units=_single_unit(
                "preview:html",
                "catalog_preview",
                "Render the HTML preview",
                {"format": "html"},
            ),
        )
    )
    registry.register(
        workflow.Capability(
            id=INDEX_READY,
            stage_id="stage:catalog-index",
            title="Build catalog index",
            worker_kind="synthetic.build_index",
            depends_on=(RECORDS_READY,),
            readiness=_readiness(INDEX_READY),
            expand_units=lambda _catalog, _scope: [
                workflow.UnitSpec(
                    id="index:catalog",
                    kind="catalog_index",
                    title="Build the catalog index",
                    parent_refs=record_refs,
                    input_payload={"index": "catalog"},
                )
            ],
        )
    )
    registry.register(
        workflow.Capability(
            id=PUBLISHED,
            stage_id="stage:catalog-publish",
            title="Publish catalog",
            worker_kind="synthetic.publish",
            depends_on=(PREVIEW_READY, INDEX_READY),
            readiness=_readiness(PUBLISHED),
            expand_units=lambda _catalog, _scope: [
                workflow.UnitSpec(
                    id="publish:catalog",
                    kind="catalog_publish",
                    title="Publish the catalog",
                    parent_refs=("preview:html", "index:catalog"),
                )
            ],
        )
    )
    return registry


def synthetic_executions(
    registry: workflow.CapabilityRegistry,
    executor,
) -> CapabilityExecutionRegistry:
    """Bind every synthetic capability to one per-unit deterministic executor.

    ``executor(stage, unit)`` returns the unit's :class:`DeterministicUnitResult`,
    which is the same binding shape production deterministic capabilities use.
    """
    executions = CapabilityExecutionRegistry()
    for capability in registry.all():
        executions.register(
            CapabilityExecution(
                capability_id=capability.id,
                implementation_hash="sha256:" + "1" * 64,
                deterministic_executor=(
                    lambda _subject, _run, _capability, stage, unit, execute=executor: (
                        execute(stage, unit)
                    )
                ),
            )
        )
    return executions


def _unit_projection(stages: list[dict]) -> list[tuple[str, list[tuple[str, str, str]]]]:
    return [
        (
            stage["capability"],
            [
                (unit["id"], unit["kind"], unit["input_sha1"])
                for unit in stage["units"]
            ],
        )
        for stage in stages
    ]


def test_synthetic_registry_dependency_closure_is_golden():
    registry = synthetic_registry()

    assert registry.closure([PUBLISHED]) == [
        SOURCES_READY,
        RECORDS_READY,
        PREVIEW_READY,
        INDEX_READY,
        PUBLISHED,
    ]
    assert {
        capability.id: capability.depends_on for capability in registry.all()
    } == {
        SOURCES_READY: (),
        RECORDS_READY: (SOURCES_READY,),
        PREVIEW_READY: (RECORDS_READY,),
        INDEX_READY: (RECORDS_READY,),
        PUBLISHED: (PREVIEW_READY, INDEX_READY),
    }


def test_synthetic_registry_readiness_and_dependency_blocking_are_golden():
    registry = synthetic_registry()
    catalog = SyntheticCatalog(
        ready_outcomes=frozenset({SOURCES_READY, PREVIEW_READY})
    )

    assert registry.workflow_state(catalog) == {
        SOURCES_READY: {
            "state": "satisfied",
            "artifact_ref": f"synthetic:{SOURCES_READY}",
        },
        RECORDS_READY: {
            "state": "missing",
            "reasons": [f"{RECORDS_READY} is absent"],
        },
        PREVIEW_READY: {
            "state": "blocked",
            "artifact_ref": f"synthetic:{PREVIEW_READY}",
            "blocking_on": [RECORDS_READY],
        },
        INDEX_READY: {
            "state": "blocked",
            "reasons": [f"{INDEX_READY} is absent"],
            "blocking_on": [RECORDS_READY],
        },
        PUBLISHED: {
            "state": "blocked",
            "reasons": [f"{PUBLISHED} is absent"],
            "blocking_on": [PREVIEW_READY, INDEX_READY],
        },
    }


def test_synthetic_materialization_and_semantic_units_are_golden_and_stable():
    registry = synthetic_registry()
    catalog = SyntheticCatalog(ready_outcomes=frozenset({SOURCES_READY}))

    first = workflow.materialize(registry, catalog, [PUBLISHED])
    reordered = SyntheticCatalog(
        ready_outcomes=frozenset({SOURCES_READY}),
        records=tuple(reversed(catalog.records)),
    )
    second = workflow.materialize(registry, reordered, [PUBLISHED])

    resolved, stages, reused = first.resolved, first.stages, first.reused
    assert resolved == [
        SOURCES_READY,
        RECORDS_READY,
        PREVIEW_READY,
        INDEX_READY,
        PUBLISHED,
    ]
    assert reused == [SOURCES_READY]
    assert [stage["id"] for stage in stages] == [
        "stage:catalog-records",
        "stage:catalog-preview",
        "stage:catalog-index",
        "stage:catalog-publish",
    ]
    assert _unit_projection(stages) == [
        (
            RECORDS_READY,
            [
                (
                    "catalog-record:alpha",
                    "catalog_record",
                    "a0c1633b2bffdc6e0940f143cc5059a4f7e410b5",
                ),
                (
                    "catalog-record:beta",
                    "catalog_record",
                    "eb49e8838e5a623e3078ddbe5c9a6eaeecc65b5f",
                ),
                (
                    "catalog-record:gamma",
                    "catalog_record",
                    "4e3080e84336a13d05a92ec4edee47f667bc1346",
                ),
            ],
        ),
        (
            PREVIEW_READY,
            [
                (
                    "preview:html",
                    "catalog_preview",
                    "0dc137db7d963b04395eba622d2644a2e9950ca1",
                )
            ],
        ),
        (
            INDEX_READY,
            [
                (
                    "index:catalog",
                    "catalog_index",
                    "aafac2609b2b8b19910a5f349749506070e65186",
                )
            ],
        ),
        (
            PUBLISHED,
            [
                (
                    "publish:catalog",
                    "catalog_publish",
                    "8c47283eccbaffdedff35496bd007bd740aa35ec",
                )
            ],
        ),
    ]
    assert _unit_projection(second.stages) == _unit_projection(stages)


def test_synthetic_stable_all_settled_is_ordered_and_failure_isolated():
    units = [
        {"id": "catalog-record:gamma"},
        {"id": "catalog-record:alpha"},
        {"id": "catalog-record:beta"},
    ]
    completed: list[str] = []

    def worker(unit: dict) -> str:
        delays = {
            "catalog-record:alpha": 0.02,
            "catalog-record:beta": 0.01,
            "catalog-record:gamma": 0.0,
        }
        time.sleep(delays[unit["id"]])
        if unit["id"] == "catalog-record:beta":
            raise RuntimeError("synthetic record failure")
        return f"proposal:{unit['id']}"

    settled = workflow.stable_all_settled(
        units,
        worker,
        max_workers=3,
        on_settled=lambda unit, _value, _error: completed.append(unit["id"]),
    )

    assert set(completed) == {unit["id"] for unit in units}
    assert [unit["id"] for unit, _value, _error in settled] == [
        "catalog-record:alpha",
        "catalog-record:beta",
        "catalog-record:gamma",
    ]
    assert [value for _unit, value, error in settled if error is None] == [
        "proposal:catalog-record:alpha",
        "proposal:catalog-record:gamma",
    ]
    assert [str(error) for _unit, _value, error in settled if error is not None] == [
        "synthetic record failure"
    ]


def test_synthetic_recovery_requeues_only_interrupted_units_and_keeps_sidecars():
    proposal_ref = {
        "path": "proposals/catalog-record%3Aalpha.json",
        "sha256": "a" * 64,
    }
    receipt_ref = {
        "path": "receipts/catalog-record%3Abeta.json",
        "sha256": "b" * 64,
    }
    workflow_state = {
        "stages": [
            {
                "id": "stage:catalog-records",
                "status": "running",
                "units": [
                    {
                        "id": "catalog-record:alpha",
                        "status": "running",
                        "attempts": 1,
                        "started_at": "2026-07-22T10:00:00Z",
                        "error": "interrupted provider call",
                        "proposal_sidecar": proposal_ref,
                        "receipt_sidecar": None,
                    },
                    {
                        "id": "catalog-record:beta",
                        "status": "succeeded",
                        "attempts": 1,
                        "started_at": "2026-07-22T09:59:00Z",
                        "finished_at": "2026-07-22T09:59:30Z",
                        "error": None,
                        "proposal_sidecar": None,
                        "receipt_sidecar": receipt_ref,
                    },
                ],
            },
            {
                "id": "stage:catalog-publish",
                "status": "awaiting_confirmation",
                "units": [
                    {
                        "id": "publish:catalog",
                        "status": "awaiting_confirmation",
                        "attempts": 1,
                        "started_at": "2026-07-22T10:01:00Z",
                        "error": None,
                    }
                ],
            },
        ]
    }

    workflow.recovery(workflow_state)

    interrupted, committed = workflow_state["stages"][0]["units"]
    assert workflow_state["stages"][0]["status"] == "queued"
    assert interrupted == {
        "id": "catalog-record:alpha",
        "status": "queued",
        "attempts": 1,
        "started_at": None,
        "error": None,
        "proposal_sidecar": proposal_ref,
        "receipt_sidecar": None,
    }
    assert committed["status"] == "succeeded"
    assert committed["receipt_sidecar"] == receipt_ref
    assert workflow.stage_counts(workflow_state["stages"][0]) == {
        "queued": 1,
        "succeeded": 1,
        "total": 2,
    }
    assert workflow_state["stages"][1]["status"] == "awaiting_confirmation"
    assert workflow_state["stages"][1]["units"][0]["status"] == (
        "awaiting_confirmation"
    )


def test_extracted_scheduler_materializes_transitions_and_finishes_generically():
    catalog = SyntheticCatalog(ready_outcomes=frozenset({SOURCES_READY}))
    run = {
        "id": "run_synthetic",
        "command": {"status": "queued"},
        "limits": {"max_execution_attempts": 2, "max_units_per_stage": 20},
    }
    runtime = SyntheticRuntime(run)
    runner: WorkflowRunner

    def complete(_stage: dict, unit: dict) -> DeterministicUnitResult:
        return DeterministicUnitResult(
            "succeeded", (f"synthetic:{unit['id']}",)
        )

    registry = synthetic_registry()
    runner = WorkflowRunner(
        subject=catalog,
        run=run,
        runtime=runtime,
        registry=registry,
        executions=synthetic_executions(registry, complete),
        finish_evaluator=lambda _subject, _workflow, _stages: FinishProjection(
            summary_markdown="# Synthetic catalog complete\n"
        ),
    )

    state = runner.materialize([PUBLISHED])
    runner.execute()

    assert state["resolved_outcomes"] == [
        SOURCES_READY,
        RECORDS_READY,
        PREVIEW_READY,
        INDEX_READY,
        PUBLISHED,
    ]
    assert state["reused_capabilities"] == [SOURCES_READY]
    assert [stage["status"] for stage in state["stages"]] == [
        "succeeded",
        "succeeded",
        "succeeded",
        "succeeded",
    ]
    assert all(
        unit["status"] == "succeeded"
        for stage in state["stages"]
        for unit in stage["units"]
    )
    assert run["status"] == "completed"
    assert run["command"]["status"] == "completed"
    assert run["summary_markdown"] == "# Synthetic catalog complete\n"
    # Activity is republished as each unit settles (not just once per stage),
    # so the visible label progresses through the stages in order...
    seen_labels = []
    for activity in runtime.activities:
        if not seen_labels or seen_labels[-1] != activity["label"]:
            seen_labels.append(activity["label"])
    assert seen_labels == [
        "Normalize catalog records",
        "Render catalog preview",
        "Build catalog index",
        "Publish catalog",
    ]
    # ...and its current/total counter climbs to completion instead of
    # staying frozen at the stage's initial current=0.
    normalize_activities = [
        activity
        for activity in runtime.activities
        if activity["label"] == "Normalize catalog records"
    ]
    assert [activity["current"] for activity in normalize_activities] == [0, 1, 2, 3]
    assert all(activity["total"] == 3 for activity in normalize_activities)
    assert runtime.events[-1] == ("summary_ready", {"run_id": "run_synthetic"})


def test_extracted_scheduler_blocks_dependencies_and_folds_partial_failure():
    catalog = SyntheticCatalog(ready_outcomes=frozenset({SOURCES_READY}))
    run = {
        "id": "run_partial",
        "command": {"status": "queued"},
        "limits": {"max_execution_attempts": 2, "max_units_per_stage": 20},
    }
    runtime = SyntheticRuntime(run)
    runner: WorkflowRunner

    def complete_or_fail(_stage: dict, unit: dict) -> DeterministicUnitResult:
        if unit["id"] == "catalog-record:beta":
            return DeterministicUnitResult("failed", error="invalid record")
        return DeterministicUnitResult("succeeded")

    registry = synthetic_registry()
    runner = WorkflowRunner(
        subject=catalog,
        run=run,
        runtime=runtime,
        registry=registry,
        executions=synthetic_executions(registry, complete_or_fail),
    )
    runner.materialize([PUBLISHED])

    runner.execute()

    stages = run["workflow"]["stages"]
    assert stages[0]["status"] == "failed"
    assert [stage["status"] for stage in stages[1:]] == [
        "blocked",
        "blocked",
        "blocked",
    ]
    assert run["workflow"]["next_outcomes"] == [
        RECORDS_READY,
        PREVIEW_READY,
        INDEX_READY,
        PUBLISHED,
    ]
    # One record failed while its siblings committed, so the run is partial, not
    # failed: the work that landed is real, and `next_outcomes` names the rest.
    assert run["status"] == "completed_with_failures"
    assert run["error"] == "invalid record"


def test_extracted_scheduler_reexpands_downstream_units_after_upstream_change():
    initial = SyntheticCatalog(ready_outcomes=frozenset(), records=())
    current = {"catalog": initial}
    run = {
        "id": "run_dynamic_expansion",
        "command": {"status": "queued"},
        "limits": {"max_execution_attempts": 2, "max_units_per_stage": 20},
    }
    runtime = SyntheticRuntime(run)
    runner: WorkflowRunner

    def complete(stage: dict, _unit: dict) -> DeterministicUnitResult:
        if stage["capability"] == SOURCES_READY:
            current["catalog"] = SyntheticCatalog(
                ready_outcomes=frozenset({SOURCES_READY}),
                records=(("delta", 40), ("epsilon", 50)),
            )
        return DeterministicUnitResult("succeeded")

    registry = synthetic_registry()
    runner = WorkflowRunner(
        subject=initial,
        run=run,
        runtime=runtime,
        registry=registry,
        executions=synthetic_executions(registry, complete),
        refresh_subject=lambda: current["catalog"],
    )
    state = runner.materialize([PUBLISHED], generation_mode="force")
    records_stage = next(
        stage for stage in state["stages"] if stage["capability"] == RECORDS_READY
    )
    assert records_stage["units"] == []

    runner.execute()

    assert [unit["id"] for unit in records_stage["units"]] == [
        "catalog-record:delta",
        "catalog-record:epsilon",
    ]
    assert {unit["status"] for unit in records_stage["units"]} == {"succeeded"}
    assert run["status"] == "completed"


def test_all_settled_fans_out_in_parallel_and_returns_semantic_order():
    """Generation may complete in any order; results come back unit-ID ordered.

    This is the scheduler affordance a capability uses when independent model
    work is worth fanning out: the expensive half runs concurrently and the
    ordering-sensitive half still sees a deterministic sequence.
    """
    catalog = SyntheticCatalog(ready_outcomes=frozenset({SOURCES_READY}))
    run = {
        "id": "run_commit_order",
        "command": {"status": "queued"},
        "limits": {
            "max_execution_attempts": 2,
            "max_units_per_stage": 20,
            "max_llm_concurrency": 3,
        },
    }
    runtime = SyntheticRuntime(run)
    completion_order: list[str] = []
    registry = synthetic_registry()
    runner = WorkflowRunner(
        subject=catalog,
        run=run,
        runtime=runtime,
        registry=registry,
        executions=synthetic_executions(
            registry, lambda _stage, _unit: DeterministicUnitResult("succeeded")
        ),
    )
    # Each unit finishes only after the one named before it has, so the
    # completion order is the reverse of the semantic order by construction
    # rather than by sleeps a loaded machine is free to reorder. A scheduler
    # that ran the units one at a time in ID order would leave alpha waiting
    # on a unit that has not started, and the order below would not hold.
    finished = {unit_id: threading.Event() for unit_id in (
        "catalog-record:alpha", "catalog-record:beta", "catalog-record:gamma",
    )}
    waits_for = {
        "catalog-record:alpha": "catalog-record:beta",
        "catalog-record:beta": "catalog-record:gamma",
        "catalog-record:gamma": None,
    }
    units = [{"id": unit_id} for unit_id in sorted(finished)]

    def generate(unit: dict) -> str:
        before = waits_for[unit["id"]]
        if before is not None:
            finished[before].wait(timeout=10)
        completion_order.append(unit["id"])
        finished[unit["id"]].set()
        return unit["id"]

    settled = runner.stable_all_settled(units, generate)

    # The units finished in reverse, but the results are semantic-ID ordered.
    assert completion_order == [
        "catalog-record:gamma",
        "catalog-record:beta",
        "catalog-record:alpha",
    ]
    assert [unit["id"] for unit, _value, _error in settled] == [
        "catalog-record:alpha",
        "catalog-record:beta",
        "catalog-record:gamma",
    ]
    assert all(error is None for _unit, _value, error in settled)


def test_extracted_scheduler_preserves_domain_projected_next_outcomes():
    catalog = SyntheticCatalog(ready_outcomes=frozenset({SOURCES_READY}))
    run = {
        "id": "run_next_outcomes",
        "command": {"status": "queued"},
        "limits": {"max_execution_attempts": 2, "max_units_per_stage": 20},
    }
    runtime = SyntheticRuntime(run)
    runner: WorkflowRunner

    def complete(_stage: dict, _unit: dict) -> DeterministicUnitResult:
        return DeterministicUnitResult("succeeded")

    registry = synthetic_registry()
    runner = WorkflowRunner(
        subject=catalog,
        run=run,
        runtime=runtime,
        registry=registry,
        executions=synthetic_executions(registry, complete),
        finish_evaluator=lambda _subject, _state, _stages: FinishProjection(
            next_outcomes=(INDEX_READY, PUBLISHED, INDEX_READY),
            terminal_status="completed_with_open_items",
        ),
    )
    runner.materialize([PUBLISHED])
    runner.execute()

    assert run["workflow"]["next_outcomes"] == [INDEX_READY, PUBLISHED]
    assert run["status"] == "completed_with_open_items"
    assert run["command"]["status"] == "completed_with_open_items"


def test_generation_modes_redo_stale_reuse_current_and_force_full_closure():
    """``stale`` is a scheduling state, not a reuse state.

    It was the other way round until the invalidation model was wired up:
    ``stale`` described currency, nothing produced it, and the scheduler
    deliberately reused it. Now an artifact that says its parent has moved is
    the one thing besides a missing artifact that a ``reuse_existing`` run
    redoes on its own, and the run records why.
    """
    catalog = SyntheticCatalog(
        ready_outcomes=frozenset(
            {SOURCES_READY, RECORDS_READY, PREVIEW_READY, INDEX_READY}
        ),
        stale_outcomes=frozenset({PUBLISHED}),
    )
    reuse_run = {"id": "reuse", "command": {"status": "queued"}}
    reuse_runner = WorkflowRunner(
        subject=catalog,
        run=reuse_run,
        runtime=SyntheticRuntime(reuse_run),
        registry=synthetic_registry(),
        executions=synthetic_executions(
            synthetic_registry(), lambda _stage, _units: None
        ),
    )

    reused = reuse_runner.materialize([PUBLISHED])

    assert reused["generation_mode"] == "reuse_existing"
    assert [stage["capability"] for stage in reused["stages"]] == [PUBLISHED]
    assert reused["stages"][0]["scheduled_because"] == "stale"
    assert reused["reused_capabilities"] == [
        SOURCES_READY,
        RECORDS_READY,
        PREVIEW_READY,
        INDEX_READY,
    ]
    assert reused["reused_capability_details"] == [
        {"capability": capability_id, "currency_status": "not_assessed"}
        for capability_id in reused["reused_capabilities"]
    ]

    force_run = {"id": "force", "command": {"status": "queued"}}
    force_runner = WorkflowRunner(
        subject=catalog,
        run=force_run,
        runtime=SyntheticRuntime(force_run),
        registry=(force_registry := synthetic_registry()),
        executions=synthetic_executions(
            force_registry, lambda _stage, _units: None
        ),
    )
    forced = force_runner.materialize([PUBLISHED], generation_mode="force")

    assert forced["generation_mode"] == "force"
    assert forced["reused_capabilities"] == []
    assert [stage["capability"] for stage in forced["stages"]] == [
        SOURCES_READY,
        RECORDS_READY,
        PREVIEW_READY,
        INDEX_READY,
        PUBLISHED,
    ]
    assert {stage["scheduled_because"] for stage in forced["stages"]} == {"forced"}


SOURCES_BASIS = "catalog:sources"


def _edge_registry(invalidate_on: tuple[str, ...]) -> workflow.CapabilityRegistry:
    """Two capabilities and one edge, with the read relationship a parameter.

    ``RECORDS_READY`` always *depends on* ``SOURCES_READY``. Whether it also
    declares the basis that capability writes is what these tests vary, because
    that — and not the edge — is what decides whether settled work is redone.
    """
    registry = workflow.CapabilityRegistry({SOURCES_BASIS: (SOURCES_READY,)})
    registry.register(
        workflow.Capability(
            id=SOURCES_READY,
            stage_id="stage:catalog-sources",
            title="Discover catalog sources",
            worker_kind="synthetic.discover_sources",
            depends_on=(),
            readiness=_readiness(SOURCES_READY),
            expand_units=_single_unit(
                "source:catalog", "catalog_source", "Discover", {"source": "catalog"}
            ),
        )
    )
    registry.register(
        workflow.Capability(
            id=RECORDS_READY,
            stage_id="stage:catalog-records",
            title="Normalize catalog records",
            worker_kind="synthetic.normalize_record",
            depends_on=(SOURCES_READY,),
            readiness=_readiness(RECORDS_READY),
            expand_units=_single_unit(
                "record:catalog", "catalog_record", "Normalize", {"record": "all"}
            ),
            invalidate_on=invalidate_on,
        )
    )
    return registry


def test_every_recorded_reason_is_one_the_scheduler_declares():
    """The four reasons are a closed set, and the frontend types mirror it."""

    for mode, catalog in (
        ("reuse_existing", SyntheticCatalog(ready_outcomes=frozenset({SOURCES_READY}))),
        ("force", SyntheticCatalog(ready_outcomes=frozenset())),
    ):
        plan = workflow.materialize(
            synthetic_registry(), catalog, [PUBLISHED], generation_mode=mode
        )
        assert plan.stages
        for stage in plan.stages:
            assert stage["scheduled_because"] in workflow.SCHEDULED_BECAUSE
        for detail in plan.reused_details:
            assert detail["currency_status"] in workflow.CURRENCY_STATUSES


def test_a_scheduled_dependency_that_is_not_a_declared_parent_is_still_reused():
    catalog = SyntheticCatalog(ready_outcomes=frozenset({RECORDS_READY}))

    plan = workflow.materialize(_edge_registry(()), catalog, [RECORDS_READY])

    # The edge orders the run and nothing more: sources are being discovered,
    # and the settled records are handed on untouched.
    assert [stage["capability"] for stage in plan.stages] == [SOURCES_READY]
    assert plan.reused == [RECORDS_READY]


def test_a_scheduled_producer_of_a_declared_parent_redoes_the_work():
    catalog = SyntheticCatalog(ready_outcomes=frozenset({RECORDS_READY}))

    plan = workflow.materialize(
        _edge_registry((SOURCES_BASIS,)), catalog, [RECORDS_READY]
    )

    assert [stage["capability"] for stage in plan.stages] == [
        SOURCES_READY,
        RECORDS_READY,
    ]
    assert plan.reused == []
    assert plan.stages[1]["scheduled_because"] == "parent_rescheduled"
    assert plan.stages[1]["scheduled_because_refs"] == [SOURCES_READY]


_RECORDS_REVIEWED = "catalog.records_reviewed"


def _redraft_registry() -> workflow.CapabilityRegistry:
    """Records that redraft when named, and a reviewer that only reads them."""

    registry = workflow.CapabilityRegistry()
    registry.register(
        workflow.Capability(
            id=RECORDS_READY,
            stage_id="stage:catalog-records",
            title="Normalize catalog records",
            worker_kind="synthetic.normalize_record",
            depends_on=(),
            readiness=_readiness(RECORDS_READY),
            expand_units=_single_unit(
                "record:catalog", "catalog_record", "Normalize", {"record": "all"}
            ),
            accepts_refs=("record",),
            redoes_named=("record",),
        )
    )
    registry.register(
        workflow.Capability(
            id=_RECORDS_REVIEWED,
            stage_id="stage:catalog-review",
            title="Review catalog records",
            worker_kind="synthetic.review_record",
            depends_on=(RECORDS_READY,),
            readiness=_readiness(_RECORDS_REVIEWED),
            expand_units=_single_unit(
                "review:catalog", "catalog_review", "Review", {"review": "all"}
            ),
            accepts_refs=("record",),
        )
    )
    return registry


def test_a_requested_outcome_redrafts_the_settled_artifact_it_was_named_with():
    """Naming a test to redraft it once ran nothing and reported success."""

    catalog = SyntheticCatalog(ready_outcomes=frozenset({RECORDS_READY}))

    plan = workflow.materialize(
        _redraft_registry(),
        catalog,
        [RECORDS_READY],
        {"target_refs": ["record:R-1", "other:X"]},
    )

    assert [stage["capability"] for stage in plan.stages] == [RECORDS_READY]
    assert plan.stages[0]["scheduled_because"] == "named"
    assert plan.stages[0]["scheduled_because_refs"] == ["record:R-1"]


def test_naming_an_artifact_for_a_downstream_outcome_does_not_redraft_it():
    """Naming a test to *run* it must not rewrite the test on the way."""

    catalog = SyntheticCatalog(ready_outcomes=frozenset({RECORDS_READY}))

    plan = workflow.materialize(
        _redraft_registry(),
        catalog,
        [_RECORDS_REVIEWED],
        {"target_refs": ["record:R-1"]},
    )

    assert plan.reused == [RECORDS_READY]
    assert [stage["capability"] for stage in plan.stages] == [_RECORDS_REVIEWED]


def test_requested_only_reuses_the_closure_and_forces_only_what_was_asked():
    """"Regenerate the report" once redrafted an out-of-date matrix first."""

    catalog = SyntheticCatalog(ready_outcomes=frozenset())

    plan = workflow.materialize(
        synthetic_registry(),
        catalog,
        [PUBLISHED],
        {"requested_only": True},
        generation_mode="force",
    )

    assert [stage["capability"] for stage in plan.stages] == [PUBLISHED]
    assert plan.stages[0]["scheduled_because"] == "forced"
    assert plan.reused == [
        SOURCES_READY,
        RECORDS_READY,
        PREVIEW_READY,
        INDEX_READY,
    ]


def test_requested_only_skips_upstream_readiness_checks():
    """Upstream capabilities reused unconditionally under requested_only do not run readiness."""
    from dataclasses import replace

    called: list[str] = []
    base = synthetic_registry()
    tracked = workflow.CapabilityRegistry()
    for capability in base.all():
        def _wrap(cap=capability):
            def _readiness(ws, scope):
                called.append(cap.id)
                return cap.readiness(ws, scope)
            return _readiness

        tracked.register(replace(capability, readiness=_wrap()))

    catalog = SyntheticCatalog(ready_outcomes=frozenset())
    plan = workflow.materialize(
        tracked,
        catalog,
        [PUBLISHED],
        {"requested_only": True},
        generation_mode="force",
    )

    assert called == [PUBLISHED]
    assert list(plan.readiness.keys()) == [PUBLISHED]
    assert all(
        detail["currency_status"] == "not_assessed"
        for detail in plan.reused_details
    )


def test_workflow_state_reuses_precomputed_readiness_from_materialize():
    """Passing plan.readiness to workflow_state avoids running readiness twice."""
    from dataclasses import replace

    calls: dict[str, int] = {}
    base = synthetic_registry()
    tracked = workflow.CapabilityRegistry()
    for capability in base.all():
        def _wrap(cap=capability):
            def _readiness(ws, scope):
                calls[cap.id] = calls.get(cap.id, 0) + 1
                return cap.readiness(ws, scope)
            return _readiness

        tracked.register(replace(capability, readiness=_wrap()))

    catalog = SyntheticCatalog(ready_outcomes=frozenset({SOURCES_READY}))
    plan = workflow.materialize(tracked, catalog, [PUBLISHED], {})
    state = tracked.workflow_state(catalog, {}, precomputed=plan.readiness)

    assert state == tracked.workflow_state(catalog, {}, precomputed=plan.readiness)
    for cap_id in plan.resolved:
        assert calls[cap_id] == 1


def test_generation_mode_normalization_is_explicit_and_deterministic():
    assert workflow.command_generation_mode({"text": "Prepare the APM"}) == (
        "reuse_existing"
    )
    assert workflow.command_generation_mode({"text": "Improve the APM"}) == "force"
    assert workflow.command_generation_mode({"text": "Generate the APM again"}) == (
        "force"
    )
    assert workflow.command_generation_mode({"text": "Regenerate the RCM"}) == "force"
    assert workflow.command_generation_mode({"text": "Refresh audit report"}) == "force"
    assert workflow.command_generation_mode(
        {"text": "Regenerate the APM", "generation_mode": "reuse_existing"}
    ) == "reuse_existing"

    try:
        workflow.normalize_generation_mode("missing_or_stale")
    except Exception as error:
        assert "reuse_existing" in str(error)
    else:
        raise AssertionError("legacy generation modes must fail closed")


def _deterministic_executions(
    registry: workflow.CapabilityRegistry,
    executor,
) -> CapabilityExecutionRegistry:
    executions = CapabilityExecutionRegistry()
    for capability in registry.all():
        executions.register(
            CapabilityExecution(
                capability_id=capability.id,
                implementation_hash="sha256:" + "4" * 64,
                deterministic_executor=executor,
            )
        )
    return executions


def test_extracted_scheduler_runs_deterministic_bindings_and_folds():
    catalog = SyntheticCatalog(ready_outcomes=frozenset({SOURCES_READY}))
    run = {
        "id": "run_deterministic",
        "command": {"status": "queued"},
        "limits": {"max_execution_attempts": 2, "max_units_per_stage": 20},
    }
    runtime = SyntheticRuntime(run)
    seen: list[tuple[str, str]] = []

    def deterministic(subject, run_arg, capability, _stage, unit):
        # The scheduler hands the deterministic executor the local subject and
        # run without wrapping either in a model pipeline.
        assert subject is catalog
        assert run_arg is run
        seen.append((capability.id, unit["id"]))
        if capability.id == PUBLISHED:
            return DeterministicUnitResult("blocked", (), "publish gate is open")
        return DeterministicUnitResult(
            "succeeded", (f"synthetic:{unit['id']}",)
        )

    registry = synthetic_registry()
    runner = WorkflowRunner(
        subject=catalog,
        run=run,
        runtime=runtime,
        registry=registry,
        executions=_deterministic_executions(registry, deterministic),
    )
    runner.materialize([PUBLISHED])
    runner.execute()

    stages = {stage["capability"]: stage for stage in run["workflow"]["stages"]}
    assert stages[RECORDS_READY]["status"] == "succeeded"
    assert {unit["status"] for unit in stages[RECORDS_READY]["units"]} == {
        "succeeded"
    }
    assert stages[RECORDS_READY]["units"][0]["result_refs"] == [
        "synthetic:catalog-record:alpha"
    ]
    # A non-succeeded deterministic status folds through the generic stage logic.
    assert stages[PUBLISHED]["status"] == "review_required"
    assert stages[PUBLISHED]["units"][0]["status"] == "blocked"
    assert stages[PUBLISHED]["units"][0]["error"] == "publish gate is open"
    assert run["status"] == "completed_with_open_items"
    assert (RECORDS_READY, "catalog-record:alpha") in seen
    assert (PUBLISHED, "publish:catalog") in seen


def test_capability_execution_requires_exactly_one_binding():
    valid = CapabilityExecution(
        capability_id="x",
        implementation_hash="sha256:" + "5" * 64,
        deterministic_executor=lambda *_args: DeterministicUnitResult("succeeded"),
    )
    assert valid.deterministic_backed
    assert not valid.pipeline_backed

    for kwargs in (
        {},
        {
            "deterministic_executor": lambda *_a: DeterministicUnitResult(
                "succeeded"
            ),
            "pipeline_binder": lambda *_a: None,
        },
    ):
        try:
            CapabilityExecution(
                capability_id="x",
                implementation_hash="sha256:" + "5" * 64,
                **kwargs,
            )
        except ValueError as error:
            assert "exactly one" in str(error)
        else:
            raise AssertionError("invalid binding count must be rejected")


def test_capability_execution_registry_rejects_duplicates_and_mismatched_graphs():
    registry = synthetic_registry()
    executions = synthetic_executions(
        registry, lambda _stage, _unit: DeterministicUnitResult("succeeded")
    )

    try:
        executions.register(
            CapabilityExecution(
                capability_id=PUBLISHED,
                implementation_hash="sha256:" + "2" * 64,
                deterministic_executor=lambda *_args: DeterministicUnitResult(
                    "succeeded"
                ),
            )
        )
    except ValueError as error:
        assert "already registered" in str(error)
    else:
        raise AssertionError("duplicate capability execution must be rejected")

    incomplete = CapabilityExecutionRegistry()
    incomplete.register(
        CapabilityExecution(
            capability_id=PUBLISHED,
            implementation_hash="sha256:" + "3" * 64,
            deterministic_executor=lambda *_args: DeterministicUnitResult(
                "succeeded"
            ),
        )
    )
    try:
        incomplete.validate(registry)
    except ValueError as error:
        assert "missing" in str(error)
        assert SOURCES_READY in str(error)
    else:
        raise AssertionError("incomplete execution registry must be rejected")


def _records_accept_named_records() -> workflow.CapabilityRegistry:
    """The synthetic graph, with only the records stage narrowable to a record."""

    base = synthetic_registry()
    registry = workflow.CapabilityRegistry()
    for capability in base.all():
        if capability.id == RECORDS_READY:
            capability = replace(capability, accepts_refs=("catalog-record",))
        registry.register(capability)
    return registry


def test_named_targets_leave_upstream_about_other_things_as_it_stands():
    """6d spike, E01: running one row's tests planned outlines, a cycle, a
    matrix and eighteen promotions first."""

    catalog = SyntheticCatalog(ready_outcomes=frozenset())
    registry = _records_accept_named_records()
    narrowed = {"target_refs": ["catalog-record:alpha"], "narrow_upstream": True}

    plan = workflow.materialize(registry, catalog, [PUBLISHED], narrowed)

    # The requested outcome runs, and so does the upstream about the target.
    assert [stage["capability"] for stage in plan.stages] == [RECORDS_READY, PUBLISHED]
    left = {item["capability"]: item for item in plan.reused_details}
    assert set(left) == {SOURCES_READY, PREVIEW_READY, INDEX_READY}
    assert all(item["outside_targets"] and item["state"] == "missing" for item in left.values())
    # About the target but already there, stale, it is left too.
    stale = SyntheticCatalog(ready_outcomes=frozenset(), stale_outcomes=frozenset({RECORDS_READY}))
    kept = workflow.materialize(registry, stale, [PUBLISHED], narrowed)
    assert [stage["capability"] for stage in kept.stages] == [PUBLISHED]
    assert {item["capability"]: item["state"] for item in kept.reused_details}[RECORDS_READY] == "stale"
    # Not narrowed, or naming the whole workspace, the closure runs as before.
    for scope in (
        {"target_refs": ["catalog-record:alpha"]},
        {"target_refs": ["workspace:current"], "narrow_upstream": True},
    ):
        whole = workflow.materialize(registry, catalog, [PUBLISHED], scope)
        assert len(whole.stages) == 5 and not whole.reused


def test_resuming_after_interruption_skips_already_blocked_stage_without_illegal_transition():
    """When an earlier stage settled as review_required with blocked units and
    a later stage was interrupted, resuming must not try blocked -> running."""
    catalog = SyntheticCatalog(ready_outcomes=frozenset({SOURCES_READY}))
    registry = synthetic_registry()
    executed: list[str] = []

    executions = CapabilityExecutionRegistry()
    for capability in registry.all():
        def make_exec(cap_id: str):
            def run_unit(_subject, _run, _cap, _stage, unit):
                executed.append(f"{cap_id}:{unit['id']}")
                return DeterministicUnitResult("succeeded")
            return run_unit

        executions.register(
            CapabilityExecution(
                capability_id=capability.id,
                implementation_hash="sha256:" + "9" * 64,
                deterministic_executor=make_exec(capability.id),
            )
        )

    run = {
        "id": "run_resume_blocked",
        "command": {"status": "interrupted"},
        "status": "interrupted",
        "events": [],
        "limits": {"max_execution_attempts": 2},
        "workflow": {
            "id": workflow.DEFAULT_WORKFLOW_ID,
            "requested_outcomes": [PUBLISHED],
            "scope": {},
            "generation_mode": "reuse_existing",
            "stages": [
                {
                    "id": "records",
                    "capability": RECORDS_READY,
                    "title": "Records",
                    "status": "review_required",
                    "units": [
                        {
                            "id": "catalog-record:alpha",
                            "kind": "catalog-record",
                            "title": "Alpha",
                            "status": "blocked",
                            "attempts": 1,
                            "error": "document_test_awaits_evidence",
                        }
                    ],
                },
                {
                    "id": "publish",
                    "capability": PUBLISHED,
                    "title": "Publish",
                    "status": "running",
                    "units": [
                        {
                            "id": "publish:catalog",
                            "kind": "publish",
                            "title": "Publish catalog",
                            "status": "running",
                            "attempts": 1,
                            "error": None,
                        }
                    ],
                },
            ],
        },
    }
    runtime = SyntheticRuntime(run)
    scheduler = WorkflowRunner(
        subject=catalog,
        run=run,
        runtime=runtime,
        registry=registry,
        executions=executions,
        dependency_policy=lambda _cap, _dep, dep_status: dep_status == "review_required",
    )
    scheduler.execute()

    assert run["status"] == "completed_with_open_items", run.get("error")
    assert run["workflow"]["stages"][0]["units"][0]["status"] == "blocked"
    assert run["workflow"]["stages"][1]["status"] == "succeeded"
    assert executed == [f"{PUBLISHED}:publish:catalog"]
