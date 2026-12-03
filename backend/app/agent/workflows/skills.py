"""Authoritative skill-run workflow definition (framework slices S2–S3).

One capability, ``skills.ran``: run one auditor-authored skill over the inputs
the request names and file its output. A ``single`` skill's unit is a bounded
model turn through the registered ``skills.single`` worker; a ``script`` skill's
unit is a local sandboxed computation. Both commit through the
``skills.output`` executor, so either way the output is a free file with the
same provenance, receipt and replay as everything else the scheduler commits.

The graph has no edges: a skill reads artifacts that already exist, and running
one never schedules the work that produced them. A skill whose inputs are not
there yet is blocked, not satisfied by running their producers first.
"""

from __future__ import annotations

from ..workflow import canonical_sha1

WORKFLOW_ID = "skills_workflow_v1"

DEPENDENCIES: dict[str, tuple[str, ...]] = {
    "skills.ran": (),
}

# A skill run invalidates nothing it reads, and nothing reads its output yet.
BASIS_PRODUCERS: dict[str, tuple[str, ...]] = {}

FULL_SKILL_OUTCOMES = ["skills.ran"]

TEMPLATE_OUTCOMES: dict[str, list[str]] = {
    "skill_run": FULL_SKILL_OUTCOMES,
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
