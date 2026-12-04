"""Framework chunk 4b: the file graph's declarations, held to the registries
and to ``audit_workflow_v3``.

Nothing reads ``app.file_types`` yet, so these tests are what keeps it true:
every file kind declared once, every name it uses registered, every content
need satisfiable, every need ordered before what needs it, and the edges of
today's graph explained — by a content need or a production input — or
recorded in ``GRAPH_MISFITS`` with the reason they are not.
"""

from __future__ import annotations

from app import artifact_kinds, file_types
from app.agent.capabilities import AUDIT_REGISTRY, REGISTRY_BY_WORKFLOW
from app.agent.context.presets import PRESETS
from app.agent.workflows import audit

CAPABILITIES = {
    capability.id: capability
    for registry in REGISTRY_BY_WORKFLOW.values()
    for capability in registry.all()
}


def _presets(capability) -> list[str]:
    context = capability.context
    if context is None:
        return []
    return [context] if isinstance(context, str) else list(dict(context).values())


def _closure(capability_id: str) -> set[str]:
    seen: set[str] = set()
    pending = list(audit.DEPENDENCIES.get(capability_id, ()))
    while pending:
        current = pending.pop()
        if current not in seen:
            seen.add(current)
            pending.extend(audit.DEPENDENCIES.get(current, ()))
    return seen


def _explanations(dependency: str, dependent: str) -> list[str]:
    """Why ``dependent`` waits for ``dependency``, from the declarations."""

    why: list[str] = []
    for kind in file_types.kinds_written_by(dependent):
        for need in file_types.file_type(kind).needs:
            if any(dependency in file_types.writers(item) for item in file_types.satisfiers(need)):
                why.append(f"{kind} needs {need.target}")
    capability = CAPABILITIES[dependent]
    for key in capability.invalidate_on:
        if dependency in audit.BASIS_PRODUCERS.get(key, ()):
            why.append(f"reads {key}")
    for preset_id in _presets(capability):
        for source in PRESETS.get(preset_id).spec.sources:
            for kind in file_types.SOURCE_TYPE_KINDS[source.source_type]:
                if dependency in file_types.writers(kind):
                    why.append(f"context {source.id} reads {kind}")
    return why


def _writers() -> set[str]:
    return {cap for item in file_types.FILE_TYPES for cap in file_types.writers(item.kind)}


def test_every_file_kind_is_declared_once_and_internal_ones_not_at_all():
    files = {
        name for name, mode in artifact_kinds.FILE_MODES.items() if mode.mode != "internal"
    }
    declared = [item.kind for item in file_types.FILE_TYPES]

    assert len(declared) == len(set(declared))
    assert set(declared) == files


def test_every_name_a_declaration_uses_is_registered():
    for item in file_types.FILE_TYPES:
        assert set(item.provides) <= set(file_types.ROLES), item.kind
        for need in item.needs:
            if need.kind:
                assert need.kind in file_types.FILE_TYPE_BY_KIND, (item.kind, need.kind)
            else:
                assert need.role in file_types.ROLES, (item.kind, need.role)
        for capability_id in file_types.writers(item.kind):
            assert capability_id in CAPABILITIES, (item.kind, capability_id)
    # Every role is provided by something, or no need could name it.
    for role in file_types.ROLES:
        assert file_types.providers(role), role


def test_every_context_source_type_is_classified():
    used = {source.source_type for preset in PRESETS.all() for source in preset.spec.sources}
    assert used <= set(file_types.SOURCE_TYPE_KINDS)
    for kinds in file_types.SOURCE_TYPE_KINDS.values():
        assert set(kinds) <= set(file_types.FILE_TYPE_BY_KIND)


def test_every_content_need_can_be_met():
    """By a producer, an import or hand authoring — however the file is made."""

    for item in file_types.FILE_TYPES:
        for need in item.needs:
            assert any(
                (target := file_types.file_type(kind)).produced_by
                or target.imported
                or target.authored
                for kind in file_types.satisfiers(need)
            ), (item.kind, need.target)


def test_a_required_need_the_graph_produces_is_produced_first():
    """Where ``audit_workflow_v3`` writes what a file needs, the capability
    writing the file waits for it, or writes it in the same unit."""

    unordered = []
    for item in file_types.FILE_TYPES:
        for producer in item.produced_by:
            if producer not in audit.DEPENDENCIES:
                continue
            for need in item.needs:
                if not need.required:
                    continue
                in_graph = {
                    capability
                    for kind in file_types.satisfiers(need)
                    for capability in file_types.file_type(kind).produced_by
                    if capability in audit.DEPENDENCIES
                }
                if in_graph and not in_graph & (_closure(producer) | {producer}):
                    unordered.append((item.kind, producer, need.target))
    assert unordered == []


def test_every_edge_between_file_writers_is_explained_or_recorded():
    """Each edge of ``audit_workflow_v3`` between two capabilities that write
    files follows from a content need or a production input — what the
    dependent's ``invalidate_on`` or context reads — or is a recorded misfit.
    The record is exact both ways, so it shrinks as the graph comes to fit."""

    writers = _writers()
    edges = {
        (dependency, dependent)
        for dependent, dependencies in audit.DEPENDENCIES.items()
        for dependency in dependencies
        if dependency in writers and dependent in writers
    }
    unexplained = {edge for edge in edges if not _explanations(*edge)}

    assert unexplained == set(file_types.GRAPH_MISFITS)
    # And it is a real check: most edges are explained.
    assert len(edges) - len(unexplained) >= 20


def test_produces_disagrees_only_where_recorded():
    found = {}
    for capability_id, capability in CAPABILITIES.items():
        written = set(file_types.kinds_written_by(capability_id))
        declared = set(capability.produces)
        if written != declared:
            found[capability_id] = (
                tuple(sorted(declared - written)), tuple(sorted(written - declared))
            )
    assert found == file_types.PRODUCES_MISMATCHES


def test_the_plan_s_examples_hold():
    """Section 4's sketch: an imported RCM meets the need, a finding and a
    report stand on criteria, and the memo informs the memorandum optionally."""

    rcm = file_types.file_type("rcm")
    assert "criteria" in rcm.provides and rcm.imported and not rcm.needs
    assert rcm.produced_by == ("planning.rcm_ready",)
    assert rcm.revised_by == ("planning.rcm_revised",)
    assert "role:criteria" in {need.target for need in file_types.file_type("finding").needs}
    assert {"finding", "role:criteria"} <= {
        need.target for need in file_types.file_type("report").needs
    }
    memo = next(
        need for need in file_types.file_type("planning").needs if need.kind == "analysis_summary"
    )
    assert not memo.required and memo.many
    assert AUDIT_REGISTRY.get("planning.rcm_ready")
