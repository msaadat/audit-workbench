"""Grouped capability composition and startup validation.

This package composes each workflow's capability registry from its grouped
modules and validates the composition against the authoritative dependency graph
that owns it — :mod:`agent.workflows.audit` for the audit lifecycle and
:mod:`agent.workflows.analysis` for the exploratory data-analysis workflow —
before any writer relies on it.

``AUDIT_REGISTRY`` and ``ANALYSIS_REGISTRY`` are the live registries for routing
and dispatch. Both are built and validated at import (startup validation), so an
inconsistent grouping, a graph mismatch, an undeclared context preset, or a
dependency cycle fails fast rather than at run time. The audit artifact hashes
the executors stamp and reconcile against are re-exported here from
:mod:`._shared`.
"""

from __future__ import annotations

from typing import Iterable

from ...workspaces import AUDIT_PLAN_WORKSPACE_KIND, DEFAULT_WORKSPACE_KIND
from ..context import PRESETS
from ..runtime import CapabilityExecutionRegistry
from ..workflow import CapabilityRegistry
from ..workflow import Capability
from ..workflows import analysis as analysis_workflow
from ..workflows import audit as audit_workflow
from ..workflows import doc_tests as doc_tests_workflow
from ..workflows import documents as documents_workflow
from ..workflows import risk_assessment as risk_workflow
from ..workflows import skills as skills_workflow
from . import (
    analysis,
    doc_tests,
    documents,
    fieldwork,
    planning,
    reporting,
    risk_assessment,
    skills,
    sources,
    tests as tests_group,
)
from ._shared import (
    all_tests,
    apm_sha1,
    planning_basis_sha1,
    rcm_row_sha1,
)


class CapabilityGroupView:
    """A subset of one grouped module's declarations, for a second workflow.

    The document capabilities are declared exactly once, in
    :mod:`agent.capabilities.documents`. The audit graph declares three of the
    four — generation, never auditor review — so it composes them through this
    view rather than through a second set of declarations that could drift.
    """

    def __init__(self, module, capability_ids: tuple[str, ...]):
        self._module = module
        self.CAPABILITY_IDS = tuple(capability_ids)
        declared = {value for value in module.CAPABILITY_IDS}
        unknown = sorted(set(self.CAPABILITY_IDS) - declared)
        if unknown:
            raise ValueError(
                f"Capability group view names undeclared capabilities: {unknown}."
            )

    def capabilities(self) -> tuple[Capability, ...]:
        wanted = set(self.CAPABILITY_IDS)
        return tuple(
            capability
            for capability in self._module.capabilities()
            if capability.id in wanted
        )


class AuditAnalysisGroup:
    """EDA E5 is opt-in to its own graph; audit retains its shipped branch."""
    CAPABILITY_IDS = tuple(
        cid for cid in analysis.CAPABILITY_IDS if cid != "analysis.inputs_ready"
    )

    @staticmethod
    def capabilities():
        from dataclasses import replace

        def legacy_scope(fn):
            return lambda ws, scope: fn(ws, {**scope, "_legacy_analysis": True})

        return tuple(
            replace(
                capability,
                depends_on=audit_workflow.DEPENDENCIES[capability.id],
                readiness=legacy_scope(capability.readiness),
                expand_units=legacy_scope(capability.expand_units),
            )
            for capability in analysis.capabilities()
            if capability.id in AuditAnalysisGroup.CAPABILITY_IDS
        )


# The audit dependency graph and outcome sets are authoritative in
# ``workflows.audit``; these re-exports keep routing call sites reading from one
# audit-domain package.
FULL_AUDIT_OUTCOMES = audit_workflow.FULL_AUDIT_OUTCOMES
TEMPLATE_OUTCOMES = audit_workflow.TEMPLATE_OUTCOMES
outcomes_for_template = audit_workflow.outcomes_for_template

FULL_ANALYSIS_OUTCOMES = analysis_workflow.FULL_ANALYSIS_OUTCOMES
ANALYSIS_TEMPLATE_OUTCOMES = analysis_workflow.TEMPLATE_OUTCOMES
analysis_outcomes_for_template = analysis_workflow.outcomes_for_template

FULL_DOCUMENT_OUTCOMES = documents_workflow.FULL_DOCUMENT_OUTCOMES
DOCUMENT_TEMPLATE_OUTCOMES = documents_workflow.TEMPLATE_OUTCOMES
document_outcomes_for_template = documents_workflow.outcomes_for_template

FULL_DOC_TEST_OUTCOMES = doc_tests_workflow.FULL_DOC_TEST_OUTCOMES
DOC_TEST_TEMPLATE_OUTCOMES = doc_tests_workflow.TEMPLATE_OUTCOMES
doc_test_outcomes_for_template = doc_tests_workflow.outcomes_for_template

# Grouped capability modules in authoritative order. Each module owns a disjoint
# slice of its workflow graph and exposes ``CAPABILITY_IDS`` plus
# ``capabilities()``. Order matters: a group's dependencies must be registered
# before its dependents so the readiness projection can resolve them, which is
# why the audit composition includes both document analysis and the independent
# data-analysis branch that the full-audit outcome order completes before APM
# preparation.
AUDIT_DOCUMENT_GROUP = CapabilityGroupView(documents, documents.AUDIT_CAPABILITY_IDS)
CAPABILITY_GROUPS = (
    sources,
    AUDIT_DOCUMENT_GROUP,
    AuditAnalysisGroup,
    planning,
    tests_group,
    fieldwork,
    reporting,
)
ANALYSIS_CAPABILITY_GROUPS = (analysis,)
DOCUMENT_CAPABILITY_GROUPS = (documents,)
DOC_TEST_CAPABILITY_GROUPS = (doc_tests,)
SKILL_CAPABILITY_GROUPS = (skills,)
RISK_CAPABILITY_GROUPS = (risk_assessment,)

FULL_SKILL_OUTCOMES = skills_workflow.FULL_SKILL_OUTCOMES
SKILL_TEMPLATE_OUTCOMES = skills_workflow.TEMPLATE_OUTCOMES
skill_outcomes_for_template = skills_workflow.outcomes_for_template

FULL_RISK_OUTCOMES = risk_workflow.FULL_RISK_OUTCOMES
RISK_TEMPLATE_OUTCOMES = risk_workflow.TEMPLATE_OUTCOMES
risk_outcomes_for_template = risk_workflow.outcomes_for_template


class AuditCompositionError(ValueError):
    """Raised when a grouped capability composition is internally inconsistent."""


def _group_ids(groups: tuple) -> tuple[str, ...]:
    return tuple(
        capability_id for group in groups for capability_id in group.CAPABILITY_IDS
    )


def grouped_capability_ids() -> tuple[str, ...]:
    """Every capability ID contributed by the audit groups, in order."""

    return _group_ids(CAPABILITY_GROUPS)


def grouped_analysis_capability_ids() -> tuple[str, ...]:
    """Every capability ID contributed by the analysis groups, in order."""

    return _group_ids(ANALYSIS_CAPABILITY_GROUPS)


def _build_registry(groups: tuple, basis_producers: dict) -> CapabilityRegistry:
    registry = CapabilityRegistry(basis_producers)
    for group in groups:
        for capability in group.capabilities():
            registry.register(capability)
    return registry


def build_audit_registry() -> CapabilityRegistry:
    """Compose the audit capability registry from the grouped modules."""

    return _build_registry(CAPABILITY_GROUPS, audit_workflow.BASIS_PRODUCERS)


def build_analysis_registry() -> CapabilityRegistry:
    """Compose the analysis capability registry from the grouped modules."""

    return _build_registry(
        ANALYSIS_CAPABILITY_GROUPS, analysis_workflow.BASIS_PRODUCERS
    )


def build_documents_registry() -> CapabilityRegistry:
    """Compose the document capability registry from the grouped modules."""

    return _build_registry(
        DOCUMENT_CAPABILITY_GROUPS, documents_workflow.BASIS_PRODUCERS
    )


def build_skills_registry() -> CapabilityRegistry:
    """Compose the skill-run capability registry."""

    return _build_registry(SKILL_CAPABILITY_GROUPS, skills_workflow.BASIS_PRODUCERS)


def build_risk_assessment_registry() -> CapabilityRegistry:
    """Compose the risk-assessment revision capability registry."""

    return _build_registry(RISK_CAPABILITY_GROUPS, risk_workflow.BASIS_PRODUCERS)


def build_doc_tests_registry() -> CapabilityRegistry:
    """Compose the document-test capability registry from the grouped modules."""

    return _build_registry(
        DOC_TEST_CAPABILITY_GROUPS, doc_tests_workflow.BASIS_PRODUCERS
    )


def _registered_preset_ids() -> frozenset[str]:
    return frozenset(preset.preset_id for preset in PRESETS.all())


def validate_composition(
    registry: CapabilityRegistry,
    *,
    dependencies: dict[str, tuple[str, ...]],
    groups: tuple,
    label: str,
    executions: CapabilityExecutionRegistry | None = None,
) -> CapabilityRegistry:
    """Validate a composed registry against its authoritative dependency graph.

    Checks that the grouped modules partition the graph exactly once, that the
    composed registry declares precisely the authoritative capabilities with the
    authoritative edges, that the dependency closure is acyclic, that every
    declared ``invalidate_on`` key names a basis the graph maps to producers,
    that every producer is a registered capability, that every declared context
    preset is registered, and — when supplied — that an execution binding exists
    for each capability.
    """

    authoritative_ids = frozenset(dependencies)

    grouped = _group_ids(groups)
    duplicates = sorted({cid for cid in grouped if grouped.count(cid) > 1})
    if duplicates:
        raise AuditCompositionError(
            "Capability groups overlap on: " + ", ".join(duplicates) + "."
        )
    grouped_set = frozenset(grouped)
    if grouped_set != authoritative_ids:
        missing = sorted(authoritative_ids - grouped_set)
        extra = sorted(grouped_set - authoritative_ids)
        raise AuditCompositionError(
            f"Grouped capability partition does not cover the {label} graph "
            f"(missing: {missing}; extra: {extra})."
        )

    declared = [capability.id for capability in registry.all()]
    declared_set = frozenset(declared)
    if declared_set != authoritative_ids:
        missing = sorted(authoritative_ids - declared_set)
        extra = sorted(declared_set - authoritative_ids)
        raise AuditCompositionError(
            f"Composed registry does not match the authoritative {label} graph "
            f"(missing: {missing}; extra: {extra})."
        )

    for capability in registry.all():
        expected = dependencies[capability.id]
        if tuple(capability.depends_on) != expected:
            raise AuditCompositionError(
                f"Capability '{capability.id}' declares dependencies "
                f"{tuple(capability.depends_on)} but the authoritative graph "
                f"requires {expected}."
            )

    # Acyclicity: closure over every capability raises on a dependency cycle.
    registry.closure(declared)

    # The invalidation model, checked in both directions. A key with no entry
    # in the graph's ``BASIS_PRODUCERS`` would silently never invalidate
    # anything, which is precisely the decorative ``invalidate_on`` this
    # validation exists to prevent from coming back; a producer naming a
    # capability this graph does not register would silently never fire.
    producers = registry.basis_producers
    for capability in registry.all():
        undeclared = [
            key for key in capability.invalidate_on if key not in producers
        ]
        if undeclared:
            raise AuditCompositionError(
                f"Capability '{capability.id}' declares invalidate_on key "
                f"'{undeclared[0]}', which the {label} graph maps to no "
                "producer. Add it to BASIS_PRODUCERS, with an empty tuple if "
                "nothing in this graph writes it."
            )
    for key, capability_ids in sorted(producers.items()):
        unknown = [
            capability_id
            for capability_id in capability_ids
            if capability_id not in declared_set
        ]
        if unknown:
            raise AuditCompositionError(
                f"Basis '{key}' names producer '{unknown[0]}', which is not a "
                f"registered {label} capability."
            )

    known_presets = _registered_preset_ids()
    for capability in registry.all():
        declaration = capability.context
        preset_ids = (
            tuple(declaration.values())
            if isinstance(declaration, dict)
            else (() if declaration is None else (declaration,))
        )
        for preset_id in preset_ids:
            if str(preset_id) not in known_presets:
                raise AuditCompositionError(
                    f"Capability '{capability.id}' declares unregistered context "
                    f"preset '{preset_id}'."
                )

    if executions is not None:
        # CapabilityExecutionRegistry.validate raises on missing/unknown bindings.
        executions.validate(registry)

    return registry


def validate_audit_composition(
    registry: CapabilityRegistry,
    *,
    executions: CapabilityExecutionRegistry | None = None,
) -> CapabilityRegistry:
    """Validate the composed registry against the authoritative audit graph."""

    return validate_composition(
        registry,
        dependencies=audit_workflow.DEPENDENCIES,
        groups=CAPABILITY_GROUPS,
        label="audit",
        executions=executions,
    )


def validate_analysis_composition(
    registry: CapabilityRegistry,
    *,
    executions: CapabilityExecutionRegistry | None = None,
) -> CapabilityRegistry:
    """Validate the composed registry against the authoritative analysis graph."""

    return validate_composition(
        registry,
        dependencies=analysis_workflow.DEPENDENCIES,
        groups=ANALYSIS_CAPABILITY_GROUPS,
        label="analysis",
        executions=executions,
    )


def validate_documents_composition(
    registry: CapabilityRegistry,
    *,
    executions: CapabilityExecutionRegistry | None = None,
) -> CapabilityRegistry:
    """Validate the composed registry against the authoritative document graph."""

    return validate_composition(
        registry,
        dependencies=documents_workflow.DEPENDENCIES,
        groups=DOCUMENT_CAPABILITY_GROUPS,
        label="documents",
        executions=executions,
    )


def validate_doc_tests_composition(
    registry: CapabilityRegistry,
    *,
    executions: CapabilityExecutionRegistry | None = None,
) -> CapabilityRegistry:
    """Validate the composed registry against the authoritative doc-test graph."""

    return validate_composition(
        registry,
        dependencies=doc_tests_workflow.DEPENDENCIES,
        groups=DOC_TEST_CAPABILITY_GROUPS,
        label="document tests",
        executions=executions,
    )


def validate_skills_composition(
    registry: CapabilityRegistry,
    *,
    executions: CapabilityExecutionRegistry | None = None,
) -> CapabilityRegistry:
    """Validate the composed registry against the authoritative skill graph."""

    return validate_composition(
        registry,
        dependencies=skills_workflow.DEPENDENCIES,
        groups=SKILL_CAPABILITY_GROUPS,
        label="skills",
        executions=executions,
    )


def validate_risk_assessment_composition(
    registry: CapabilityRegistry,
    *,
    executions: CapabilityExecutionRegistry | None = None,
) -> CapabilityRegistry:
    """Validate the composed registry against the authoritative risk-assessment graph."""

    return validate_composition(
        registry,
        dependencies=risk_workflow.DEPENDENCIES,
        groups=RISK_CAPABILITY_GROUPS,
        label="risk assessment",
        executions=executions,
    )


# Startup validation: build and validate each grouped composition at import time.
AUDIT_REGISTRY = validate_audit_composition(build_audit_registry())
ANALYSIS_REGISTRY = validate_analysis_composition(build_analysis_registry())
DOCUMENTS_REGISTRY = validate_documents_composition(build_documents_registry())
DOC_TESTS_REGISTRY = validate_doc_tests_composition(build_doc_tests_registry())
SKILLS_REGISTRY = validate_skills_composition(build_skills_registry())
RISK_ASSESSMENT_REGISTRY = validate_risk_assessment_composition(
    build_risk_assessment_registry()
)
# The live registry name used by routing and audit dispatch.
REGISTRY = AUDIT_REGISTRY

# Every registry a workflow run may be scheduled against, keyed by the
# authoritative workflow definition ID persisted on the run.
REGISTRY_BY_WORKFLOW = {
    audit_workflow.WORKFLOW_ID: AUDIT_REGISTRY,
    analysis_workflow.WORKFLOW_ID: ANALYSIS_REGISTRY,
    documents_workflow.WORKFLOW_ID: DOCUMENTS_REGISTRY,
    doc_tests_workflow.WORKFLOW_ID: DOC_TESTS_REGISTRY,
    skills_workflow.WORKFLOW_ID: SKILLS_REGISTRY,
    risk_workflow.WORKFLOW_ID: RISK_ASSESSMENT_REGISTRY,
}


def document_analysis_outcomes(workspace_kind: str) -> tuple[str, ...]:
    """The Documents command, whether started by chat, a file or the API."""
    if workspace_kind == AUDIT_PLAN_WORKSPACE_KIND:
        return documents_workflow.NARRATIVE_OUTCOMES
    return tuple(FULL_DOCUMENT_OUTCOMES)


def available_outcomes(workspace_kind: str) -> set[str]:
    """Public goals only. A prerequisite need not itself be callable."""
    if workspace_kind == AUDIT_PLAN_WORKSPACE_KIND:
        return {*FULL_RISK_OUTCOMES, *document_analysis_outcomes(workspace_kind)}
    if workspace_kind != DEFAULT_WORKSPACE_KIND:
        return set()
    return {
        capability.id
        for workflow_id, registry in REGISTRY_BY_WORKFLOW.items()
        if workflow_id != risk_workflow.WORKFLOW_ID
        for capability in registry.all()
    }


def workflow_for_outcomes(outcomes) -> str | None:
    """The workflow definition ID that declares every requested outcome.

    Returns ``None`` when no registered workflow declares every requested
    outcome, so a caller fails closed instead of materializing a mixed closure.

    The document capabilities are declared by two graphs — their own workflow and,
    for generation only, the audit graph that depends on them — so a match is
    resolved to the *narrowest* workflow that declares everything requested.
    "Analyze these documents" is then the document workflow rather than an audit
    whose other outcomes were never asked for, while an APM-plus-analysis set
    resolves to the audit graph that deliberately declares both.
    """

    requested = set(str(value) for value in outcomes or [])
    if not requested:
        return None
    matches = [
        (len({capability.id for capability in registry.all()}), workflow_id)
        for workflow_id, registry in REGISTRY_BY_WORKFLOW.items()
        if requested <= {capability.id for capability in registry.all()}
    ]
    if not matches:
        return None
    return min(matches)[1]


def workflow_state(
    workspace, scope: dict | None = None, *, only: Iterable[str] | None = None
) -> dict[str, dict]:
    """Deterministic readiness projection for every audit capability.

    ``only`` narrows the sweep to those capabilities and their dependency
    closure — see :meth:`CapabilityRegistry.workflow_state`.
    """
    from ... import doc_tests as doc_tests_service

    with doc_tests_service.request_cache_scope():
        return REGISTRY.workflow_state(workspace, scope, only=only)


def analysis_workflow_state(
    workspace, scope: dict | None = None, *, only: Iterable[str] | None = None
) -> dict[str, dict]:
    """Deterministic readiness projection for every analysis capability."""

    return ANALYSIS_REGISTRY.workflow_state(workspace, scope, only=only)


def documents_workflow_state(
    workspace, scope: dict | None = None, *, only: Iterable[str] | None = None
) -> dict[str, dict]:
    """Deterministic readiness projection for every document capability."""
    from ... import doc_tests as doc_tests_service

    with doc_tests_service.request_cache_scope():
        return DOCUMENTS_REGISTRY.workflow_state(workspace, scope, only=only)


def doc_tests_workflow_state(
    workspace, scope: dict | None = None, *, only: Iterable[str] | None = None
) -> dict[str, dict]:
    """Deterministic readiness projection for every document-test capability."""
    from ... import doc_tests as doc_tests_service

    with doc_tests_service.request_cache_scope():
        return DOC_TESTS_REGISTRY.workflow_state(workspace, scope, only=only)


__all__ = [
    "ANALYSIS_CAPABILITY_GROUPS",
    "ANALYSIS_REGISTRY",
    "ANALYSIS_TEMPLATE_OUTCOMES",
    "AUDIT_DOCUMENT_GROUP",
    "AUDIT_REGISTRY",
    "AuditCompositionError",
    "CAPABILITY_GROUPS",
    "CapabilityGroupView",
    "DOC_TESTS_REGISTRY",
    "DOC_TEST_CAPABILITY_GROUPS",
    "DOC_TEST_TEMPLATE_OUTCOMES",
    "DOCUMENT_CAPABILITY_GROUPS",
    "DOCUMENT_TEMPLATE_OUTCOMES",
    "DOCUMENTS_REGISTRY",
    "FULL_ANALYSIS_OUTCOMES",
    "FULL_DOC_TEST_OUTCOMES",
    "FULL_AUDIT_OUTCOMES",
    "FULL_DOCUMENT_OUTCOMES",
    "REGISTRY",
    "REGISTRY_BY_WORKFLOW",
    "RISK_ASSESSMENT_REGISTRY",
    "RISK_TEMPLATE_OUTCOMES",
    "FULL_RISK_OUTCOMES",
    "build_risk_assessment_registry",
    "risk_outcomes_for_template",
    "validate_risk_assessment_composition",
    "SKILLS_REGISTRY",
    "SKILL_TEMPLATE_OUTCOMES",
    "FULL_SKILL_OUTCOMES",
    "build_skills_registry",
    "skill_outcomes_for_template",
    "validate_skills_composition",
    "TEMPLATE_OUTCOMES",
    "analysis_outcomes_for_template",
    "analysis_workflow_state",
    "apm_sha1",
    "build_analysis_registry",
    "build_audit_registry",
    "build_doc_tests_registry",
    "build_documents_registry",
    "doc_test_outcomes_for_template",
    "doc_tests_workflow_state",
    "document_outcomes_for_template",
    "documents_workflow_state",
    "grouped_analysis_capability_ids",
    "grouped_capability_ids",
    "outcomes_for_template",
    "all_tests",
    "available_outcomes",
    "document_analysis_outcomes",
    "planning_basis_sha1",
    "rcm_row_sha1",
    "validate_analysis_composition",
    "validate_audit_composition",
    "validate_composition",
    "validate_doc_tests_composition",
    "validate_documents_composition",
    "workflow_for_outcomes",
    "workflow_state",
]
