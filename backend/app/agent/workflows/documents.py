"""Authoritative document-analysis workflow definition.

This module is the single source of truth for the document-analysis lifecycle
*structure*: the workflow identity, its hash-identified metadata, the capability
dependency graph, and the goal-template outcome sets. Capability modules attach
readiness, unit expansion, context, workers, and executors to the capability IDs
declared here; they do not redefine the edges.

``documents.text_ready`` extracts document text deterministically,
``documents.categorized`` reads each document's opening page and says what this
engagement holds it as — planning material or transaction evidence,
``documents.types_classified`` names what each document *is* from the closed
global catalog, ``documents.evidence_read`` reads every evidence document whole
against its type's accumulating master, ``documents.schemas_stamped`` writes
those readings into one frozen schema per type,
``documents.analysis_chunks_ready`` maps each bounded source chunk through one
model worker and persists a run-local proposal per chunk,
``documents.analysis_generated`` reduces those proposals into one durable
analysis artifact, and ``documents.analysis_reviewed`` is the separate outcome an
auditor — never the agent — settles.

The first three capabilities are also declared by the audit graph, where
``planning.context_ready`` depends on ``documents.analysis_generated`` so
planning consumes generated analyses rather than falling back to raw document
text. The declarations live here and in :mod:`agent.capabilities.documents`
exactly once; the audit graph reuses them rather than restating a second
implementation.

The generic ``WorkflowRunner`` never imports this module — it receives a
capability registry by composition. Only the document-domain composition in the
grouped ``capabilities`` package reads the graph.
"""

from __future__ import annotations

from ..workflow import canonical_sha1

# Authoritative workflow identity persisted on every standalone document run.
WORKFLOW_ID = "documents_workflow_v1"

# The document-analysis dependency graph. Each capability ID maps to its direct
# dependencies in declaration order. The chain is linear: every later outcome
# consumes exactly what the previous one made durable.
DEPENDENCIES: dict[str, tuple[str, ...]] = {
    "documents.text_ready": (),
    "documents.pages_transcribed": ("documents.text_ready",),
    "documents.outline_ready": (
        "documents.text_ready",
        "documents.pages_transcribed",
    ),
    "documents.categorized": ("documents.pages_transcribed",),
    "documents.segmented": ("documents.pages_transcribed", "documents.categorized"),
    "documents.types_classified": ("documents.segmented",),
    "documents.evidence_read": ("documents.types_classified",),
    "documents.schemas_stamped": ("documents.evidence_read",),
    # The *schema* edge is gone, and its absence is the point: this capability
    # carries planning prose, which needs no vocabulary, and leaving it would
    # make every policy summary wait on the whole evidence read for nothing.
    #
    # The *category* edge replaces it and is not optional. This pass excludes
    # transaction evidence, which now has its own read, and it excludes it by
    # category — so a document whose category has not been read yet would be
    # chunked as prose and then read again as evidence, producing one document
    # analysed twice under two vocabularies. Which is the drift the read
    # removes, relocated.
    "documents.analysis_chunks_ready": (
        "documents.text_ready",
        "documents.pages_transcribed",
        "documents.outline_ready",
        "documents.categorized",
    ),
    "documents.analysis_groups_merged": ("documents.analysis_chunks_ready",),
    "documents.analysis_generated": ("documents.analysis_groups_merged",),
    "documents.analysis_reviewed": ("documents.analysis_generated",),
    # Requested capabilities, off every template and off the audit graph: the
    # gap assessment (framework 4d). The first makes the requirement register
    # from a regulation's section notes (or takes the one named) and adds the
    # coverage column for the policies named; the second judges every
    # requirement against clauses retrieved from those policies and fills it.
    "documents.requirements_registered": ("documents.analysis_chunks_ready",),
    "documents.requirements_mapped": ("documents.requirements_registered",),
    # A checklist is two stages as a gap assessment is: the register made
    # from the source, then a column filled over it. Here the column is the
    # review scope — which requirements are checked per instance — so a
    # checklist runs ``requirements_registered`` and this, never
    # ``requirements_mapped``. Requested, off every template.
    "documents.checklist_scoped": ("documents.requirements_registered",),
}

# The capabilities the audit graph also declares. Auditor review is deliberately
# excluded: an audit run must never wait on, or imply, an auditor's review of a
# generated analysis.
AUDIT_CAPABILITY_IDS: tuple[str, ...] = (
    "documents.text_ready",
    "documents.pages_transcribed",
    "documents.outline_ready",
    "documents.categorized",
    "documents.segmented",
    "documents.types_classified",
    "documents.evidence_read",
    "documents.schemas_stamped",
    "documents.analysis_chunks_ready",
    "documents.analysis_groups_merged",
    "documents.analysis_generated",
)

# Which capabilities write each artifact an ``invalidate_on`` key names — see
# ``workflows.audit.BASIS_PRODUCERS`` for what the mapping is for. Every
# capability here reads ``documents``, and the generation chain is what writes
# it; auditor review settles a judgement about an analysis and produces no
# document artifact anything downstream reads.
BASIS_PRODUCERS: dict[str, tuple[str, ...]] = {
    "documents": AUDIT_CAPABILITY_IDS,
}


# A narrative reading pulls in extraction, transcription, outline, category,
# section notes and reduction through its dependencies. It never requests the
# separate transaction evidence branch or a register.
NARRATIVE_OUTCOMES = ("documents.analysis_generated",)

# "Analyze these documents" requests the generated outcome. Auditor review is
# never requested on the agent's behalf.
FULL_DOCUMENT_OUTCOMES = [
    "documents.outline_ready",
    "documents.categorized",
    "documents.segmented",
    "documents.types_classified",
    "documents.schemas_stamped",
    *NARRATIVE_OUTCOMES,
]

# Goal-template routing to requested outcome sets.
TEMPLATE_OUTCOMES: dict[str, list[str]] = {
    "document_analysis": FULL_DOCUMENT_OUTCOMES,
}


def dependencies(capability_id: str) -> tuple[str, ...]:
    """Return the authoritative direct dependencies for a capability ID."""

    return DEPENDENCIES[capability_id]


def outcomes_for_template(template: str) -> list[str] | None:
    values = TEMPLATE_OUTCOMES.get(str(template or ""))
    return list(values) if values is not None else None


def definition_hash() -> str:
    """Hash-identify the authoritative document workflow definition.

    The hash covers the workflow identity and the full normalized dependency
    graph and the basis-producer mapping that decides what a run's own writes
    invalidate, so any edge change, capability addition, reordering of a
    capability's dependencies, or change to which capability writes a basis
    changes the workflow definition hash. Behavior
    attached to capability IDs (readiness, workers, executors) is hashed
    separately at the capability level and is intentionally not folded in here.
    """

    return canonical_sha1(
        {
            "workflow_id": WORKFLOW_ID,
            "dependencies": {
                capability_id: list(deps)
                for capability_id, deps in DEPENDENCIES.items()
            },
            "basis_producers": {
                key: list(producers)
                for key, producers in BASIS_PRODUCERS.items()
            },
        }
    )
