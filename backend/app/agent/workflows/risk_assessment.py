"""Authoritative risk-assessment revision workflow (Phase 3, §5.3 & §10).

One capability, ``risk.revised``: reads the methodology, in-scope universe
units, current top-down drivers, optional attached documents, and the auditor's
instruction through the ``risk.universe`` context preset and ``risk.revision``
worker, validates the proposal deterministically, presents every driver and
unit change for approval with exact Polars before -> after projections, and
commits accepted changes atomically through the ``risk.revision`` executor.
"""

from __future__ import annotations

from ..workflow import canonical_sha1

WORKFLOW_ID = "risk_assessment_workflow_v1"

DEPENDENCIES: dict[str, tuple[str, ...]] = {
    "risk.revised": (),
}

BASIS_PRODUCERS: dict[str, tuple[str, ...]] = {}

FULL_RISK_OUTCOMES = ["risk.revised"]

TEMPLATE_OUTCOMES: dict[str, list[str]] = {
    "risk_revision": FULL_RISK_OUTCOMES,
}


def dependencies(capability_id: str) -> tuple[str, ...]:
    return DEPENDENCIES[capability_id]


def outcomes_for_template(template: str) -> list[str] | None:
    values = TEMPLATE_OUTCOMES.get(str(template or ""))
    return list(values) if values is not None else None


def definition_hash() -> str:
    return canonical_sha1(
        {
            "workflow_id": WORKFLOW_ID,
            "dependencies": {
                capability_id: list(deps) for capability_id, deps in DEPENDENCIES.items()
            },
            "basis_producers": {
                key: list(producers) for key, producers in BASIS_PRODUCERS.items()
            },
        }
    )
