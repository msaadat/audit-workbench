"""Deterministic execution for the document-analysis workflow.

Two concerns live here, neither of which calls a model:

``extract_text`` is the deterministic readiness computation behind
``documents.text_ready``. It adapts the existing document service rather than
re-implementing extraction, and it is idempotent by source hash.

``documents.analysis`` is the single persistence executor for a generated
document analysis. It guards on the document's material parent hash, writes the
durable artifact through the existing ``document_analysis`` sidecar contract, and
reconciles an interrupted commit by proving the artifact on disk carries this
run's exact unit and content identity — so an interruption never leaves a second
generated artifact behind.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass, field

from collections.abc import Sequence

from ... import (
    artifact_provenance,
    cycle_vouching,
    document_analysis,
    document_classification,
    document_masters,
    document_requirements,
    document_schemas,
    documents as document_service,
    requirement_registers,
)
from ..capabilities import documents as document_capabilities
from ...workspace_transactions import ParentConflict, mutate, parent_hashes
from ...workspaces import Workspace, WorkspaceError
from .model import (
    EXECUTORS,
    ExecutorConcurrency,
    ExecutorDefinition,
    ExecutorReconciliation,
    ExecutorRequest,
    ExecutorResult,
)

ANALYSIS_EXECUTOR_ID = "documents.analysis"
SECTION_NOTE_EXECUTOR_ID = "documents.section_note"
REQUIREMENT_MAPPING_EXECUTOR_ID = "documents.requirement_mapping"
TRANSCRIPT_EXECUTOR_ID = "documents.transcript"
CATEGORY_EXECUTOR_ID = "documents.category"
CLASSIFICATION_EXECUTOR_ID = "documents.classification"
READ_EXECUTOR_ID = "documents.read"
STAMP_EXECUTOR_ID = "documents.stamp"

DOCUMENT_TEXT_UNAVAILABLE = "document_has_no_extractable_text"
DOCUMENT_TYPE_PRESERVED = "auditor_owned_document_type_preserved"
DOCUMENT_REQUIRES_VISION = "document_requires_vision"
SUPPLIED_NOT_READ = "supplied_not_read"
DOCUMENT_VISUAL_SOURCE_UNSUPPORTED = "document_visual_source_unsupported"
VISUAL_PREPARATION_FAILED = "visual_preparation_failed"
# Coverage reason for pages whose chunks were analysed but whose consolidation
# group produced no digest, as distinct from pages a merge budget left out.
GROUP_MERGE_FAILED = "group_merge_failed"
DOCUMENT_REVIEW_REQUIRED = "generated_analysis_awaits_auditor_review"
PARTIAL_COVERAGE = "analysis_coverage_is_partial"


def _sha256_text(value: str) -> str:
    return f"sha256:{hashlib.sha256(value.encode('utf-8')).hexdigest()}"


def document_ref(document_id: str) -> str:
    """The stable material-parent reference for one engagement document."""

    return f"document:{document_id}"


def analysis_ref(document_id: str) -> str:
    """The stable artifact reference for one document's generated analysis."""

    return f"document_analysis:{document_id}"


def _plain_json(value: object) -> object:
    """Detach recursively frozen executor input before durable persistence."""

    if isinstance(value, Mapping):
        return {str(key): _plain_json(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain_json(item) for item in value]
    return value


# --------------------------------------------------------------------------- #
# documents.text_ready (P9.3)
# --------------------------------------------------------------------------- #
def extract_text(workspace: Workspace, document_id: str, *, force: bool = False) -> dict:
    """Extract one document's text through the existing document service.

    Extraction is content-addressed: a cached payload whose ``source_sha1``
    matches the current document is returned untouched, so a repeated or resumed
    unit performs no work and produces no second artifact. That idempotence is
    why extraction needs no registered executor, receipt, or reconciler — there
    is no state a repeat could corrupt.
    """
    return document_service.extract_document(workspace, document_id, force=force)


# --------------------------------------------------------------------------- #
# documents.analysis_generated (P9.7)
# --------------------------------------------------------------------------- #
@dataclass
class DocumentAnalysisExecutorTarget:
    """Mutable target for one document's generated-analysis commit."""

    workspace: Workspace
    run_id: str
    document_id: str
    extracted: Mapping[str, object] = field(default_factory=dict)
    action: str = "analyze"

    def __post_init__(self) -> None:
        if not isinstance(self.workspace, Workspace):
            raise ValueError("Document analysis target requires a Workspace.")
        for field_name in ("run_id", "document_id"):
            value = str(getattr(self, field_name) or "").strip()
            if not value:
                raise ValueError(f"Document analysis target requires a {field_name}.")
            setattr(self, field_name, value)
        if self.action not in {"analyze", "refresh"}:
            raise ValueError("Document analysis action must be analyze or refresh.")
        if not isinstance(self.extracted, Mapping) or not (
            self.extracted.get("pages")
        ):
            raise ValueError("Document analysis target requires an extraction payload.")


def _reading_fields(workspace: Workspace, proposal: Mapping) -> dict:
    profile = document_analysis.reading_profile(workspace)
    fields = {
        "reading_profile": profile,
        "reading_profile_version": document_analysis.prompt_version(workspace),
    }
    reading = proposal.get("planning_reading")
    if profile == document_analysis.ANNUAL_PLANNING:
        if not isinstance(reading, Mapping) or not reading:
            raise WorkspaceError("An annual planning reading is required in this workspace.")
        fields["planning_reading"] = _plain_json(reading)
        fields["abstract_markdown"] = str(proposal.get("abstract_markdown") or "")
    elif reading:
        raise WorkspaceError("A planning reading cannot replace an engagement analysis.")
    return fields


def _validated_analysis(
    request: ExecutorRequest, target: object
) -> tuple[DocumentAnalysisExecutorTarget, dict]:
    if not isinstance(target, DocumentAnalysisExecutorTarget):
        raise WorkspaceError(
            "Document analysis executor requires a DocumentAnalysisExecutorTarget."
        )
    parent_ref = document_ref(target.document_id)
    if set(request.expected_parents) != {parent_ref}:
        raise WorkspaceError(
            "Document analysis executor requires exactly its document parent hash."
        )
    summary = str(request.proposal.get("summary_markdown") or "").strip()
    notes = str(request.proposal.get("audit_notes_markdown") or "").strip()
    if not summary or not notes:
        raise WorkspaceError("The accepted document analysis is incomplete.")
    coverage = request.proposal.get("coverage")
    if not isinstance(coverage, Mapping) or not str(coverage.get("state") or ""):
        raise WorkspaceError("The accepted document analysis declares no coverage.")
    payload = {
        **_reading_fields(target.workspace, request.proposal),
        "derived_text_markdown": str(
            request.proposal.get("derived_text_markdown")
            or request.proposal.get("transcription_markdown")
            or ""
        ).strip(),
        "abstract_markdown": str(
            request.proposal.get("abstract_markdown") or ""
        ).strip(),
        "summary_markdown": summary,
        "summary_origin": str(
            request.proposal.get("summary_origin") or "model"
        ),
        "audit_notes_markdown": notes,
        "citations": [
            _plain_json(citation)
            for citation in request.proposal.get("citations") or []
            if isinstance(citation, Mapping)
        ],
        "coverage": _plain_json(coverage),
        # Retained for non-cycle/simple-vouching analyses already using this
        # generic document field surface. New cycle evidence is persisted in
        # the exact registry-backed collections below.
        "fields": _plain_json(request.proposal.get("fields") or {}),
        "registry": _plain_json(request.proposal.get("registry") or {}),
        "record_fragments": _plain_json(
            request.proposal.get("record_fragments") or []
        ),
        "records": _plain_json(request.proposal.get("records") or []),
        "unresolved_fragments": _plain_json(
            request.proposal.get("unresolved_fragments") or []
        ),
        "conflicts": _plain_json(request.proposal.get("conflicts") or []),
        "analysis_profile": str(
            request.proposal.get("analysis_profile") or "standard"
        ),
        "schema_ref": _plain_json(request.proposal.get("schema_ref") or {}),
        "vision_used": bool(request.proposal.get("vision_used")),
        "generation_profiles": [
            _plain_json(profile)
            for profile in request.proposal.get("generation_profiles") or []
            if isinstance(profile, Mapping)
        ],
        "prepared_media_set_hash": str(
            request.proposal.get("prepared_media_set_hash") or ""
        ),
    }
    if payload["analysis_profile"] == "structured":
        # The stamp is checked at commit time, not only on read: a schema
        # re-derived while this run was in flight means the extraction was made
        # against fields that are no longer current, and storing it would leave
        # an analysis nothing can safely interpret.
        #
        # An auditor retyping the document mid-run opens the same window from
        # the other side — the schema this was read against is untouched and
        # still current, it is simply no longer this document's schema — so the
        # type is compared here too. Readiness would re-expand the chunks on the
        # next run either way; committing an extraction already known to be
        # under the wrong type and reporting the unit as succeeded would not.
        current_type = document_classification.document_type(
            target.workspace, target.document_id
        )
        if not document_schemas.is_current_for(
            target.workspace, payload.get("schema_ref"), current_type
        ):
            raise WorkspaceError(
                "This extraction was made against a schema that is no longer "
                f"current for '{current_type or 'this document'}'."
            )
    if payload["analysis_profile"] == "voucher":
        if payload["summary_origin"] != "structured_evidence":
            raise WorkspaceError(
                "Voucher summaries must be derived from structured evidence."
            )
        try:
            reduction = cycle_vouching.validate_evidence_reduction(
                {
                    "registry": payload["registry"],
                    "records": payload["records"],
                    "unresolved_fragments": payload["unresolved_fragments"],
                    "conflicts": payload["conflicts"],
                }
            )
            if any(
                str(record.get("document_id") or "") != target.document_id
                for record in reduction["records"]
            ):
                raise WorkspaceError(
                    "A reduced evidence record names a different document."
                )
        except cycle_vouching.CycleSchemaError as error:
            raise WorkspaceError(str(error)) from error
    return target, payload


def _analysis_result(
    request: ExecutorRequest,
    workspace: Workspace,
    *,
    revision_before: int,
    document_id: str,
    artifact: Mapping[str, object],
) -> ExecutorResult:
    refs = [analysis_ref(document_id)]
    coverage = dict(artifact.get("coverage") or {})
    return ExecutorResult(
        executor_id=request.executor_id,
        capability_id=request.capability_id,
        unit_id=request.unit_id,
        workspace_revision_before=revision_before,
        workspace_revision_after=workspace.revision,
        artifact_refs=refs,
        applied_parents=dict(request.expected_parents),
        postcondition_hashes=parent_hashes(workspace, refs),
        output={
            "status": "committed",
            "document_id": document_id,
            "analysis_id": str(artifact.get("id") or ""),
            "content_sha1": str(artifact.get("content_sha1") or ""),
            "coverage_state": str(coverage.get("state") or ""),
            "omitted_pages": [int(page) for page in coverage.get("omitted_pages") or []],
            "citations": len(list(artifact.get("citations") or [])),
            # The structured half needs its own counts. A receipt that reported
            # only citations could not distinguish a committed analysis that
            # produced five records from one that produced none, so a repair that
            # quietly dropped evidence left no trace in the audit trail.
            "record_fragments": len(list(artifact.get("record_fragments") or [])),
            "records": len(list(artifact.get("records") or [])),
            "unresolved_fragments": len(
                list(artifact.get("unresolved_fragments") or [])
            ),
            "conflicts": len(list(artifact.get("conflicts") or [])),
            "vision_used": bool(artifact.get("vision_used")),
            "derived_text_sha256": str(
                artifact.get("derived_text_sha256") or ""
            ),
            "prepared_media_set_hash": str(
                artifact.get("prepared_media_set_hash") or ""
            ),
        },
    )


def execute_document_analysis(
    request: ExecutorRequest, raw_target: object
) -> ExecutorResult:
    """Commit one document's generated analysis under its own parent guard.

    The artifact lands in the existing ``Documents/.analysis`` sidecars through
    ``document_analysis.persist_analysis``, which already owns candidate-versus-
    active placement, auditor-override preservation, review-state transitions,
    and the status catalog. The transaction exists to guard the commit on the
    document's material parent hash and to publish one workspace revision, so a
    concurrent replacement of the source is a conflict rather than an analysis of
    text that no longer exists.
    """
    target, payload = _validated_analysis(request, raw_target)
    state: dict[str, object] = {}

    def commit(fresh: Workspace) -> dict:
        state["revision_before"] = fresh.revision
        document = next(
            (
                item
                for item in fresh.documents
                if str(item.get("id")) == target.document_id
            ),
            None,
        )
        if document is None:
            raise WorkspaceError(f"Document '{target.document_id}' not found.")
        profiles = list(payload.get("generation_profiles") or [])
        legacy_profile = next(
            (
                profile
                for profile in profiles
                if str(profile.get("name") or "") == "agent"
            ),
            profiles[0] if profiles else {},
        )
        document_analysis.persist_analysis(
            fresh,
            document,
            dict(target.extracted),
            payload,
            provider=legacy_profile.get("provider"),
            model=legacy_profile.get("model"),
            action=target.action,
            coverage=dict(payload["coverage"]),
            agent_run_id=target.run_id,
            unit_id=request.unit_id,
            provenance=artifact_provenance.stamp(request, run_id=target.run_id),
        )
        return document_analysis.generated_record(fresh, target.document_id) or {}

    committed = mutate(
        target.workspace,
        commit,
        expected_parents=request.expected_parents,
    )
    target.workspace = committed.workspace
    try:
        from ... import document_search

        if (
            document_search.manifest_state(
                committed.workspace, target.document_id
            ).get("state")
            == "stale"
        ):
            document_search.enqueue_indexing(
                committed.workspace, [target.document_id], reason="analysis"
            )
    except Exception:
        pass
    return _analysis_result(
        request,
        committed.workspace,
        revision_before=int(state["revision_before"]),
        document_id=target.document_id,
        artifact=dict(committed.value),
    )


def reconcile_document_analysis(
    request: ExecutorRequest,
    raw_target: object,
) -> ExecutorReconciliation:
    """Classify an interrupted document-analysis commit.

    Persisting an analysis does not change the document entry, so parent equality
    cannot prove the commit never ran. The artifact's own identity does: a
    generated record carrying this run id, this semantic unit, and this proposal's
    content hash proves the commit applied. Anything else — including a stale
    analysis from an earlier run that an explicit regeneration is replacing — is
    ``not_applied``, so the executor runs exactly once and never appends a second
    artifact for the same unit.
    """
    target, payload = _validated_analysis(request, raw_target)
    parent_ref = document_ref(target.document_id)
    current = Workspace(target.workspace.root)
    actual = parent_hashes(current, [parent_ref])[parent_ref]
    expected = request.expected_parents[parent_ref]
    if actual != expected:
        return ExecutorReconciliation(
            "conflict",
            reason=str(ParentConflict(parent_ref, expected, actual, current.revision)),
        )
    artifact = document_analysis.generated_record(current, target.document_id)
    if artifact is None:
        return ExecutorReconciliation("not_applied")
    if (
        artifact.get("agent_run_id") != target.run_id
        or artifact.get("unit_id") != request.unit_id
        or artifact.get("content_sha1")
        != document_analysis.analysis_content_sha1(payload)
    ):
        return ExecutorReconciliation("not_applied")
    if current.revision <= request.expected_revision:
        return ExecutorReconciliation("not_applied")
    target.workspace = current
    return ExecutorReconciliation(
        "already_applied",
        result=_analysis_result(
            request,
            current,
            revision_before=max(request.expected_revision, current.revision - 1),
            document_id=target.document_id,
            artifact=artifact,
        ),
        reason="This run's generated document analysis already holds.",
    )


# --------------------------------------------------------------------------- #
# document category
# --------------------------------------------------------------------------- #
@dataclass
class DocumentCategoryExecutorTarget:
    """Mutable target for one document's category assignment."""

    workspace: Workspace
    run_id: str
    document_id: str

    def __post_init__(self) -> None:
        if not isinstance(self.workspace, Workspace):
            raise ValueError("Document category target requires a Workspace.")
        for field_name in ("run_id", "document_id"):
            value = str(getattr(self, field_name) or "").strip()
            if not value:
                raise ValueError(f"Document category target requires a {field_name}.")
            setattr(self, field_name, value)


def _category_result(
    request: ExecutorRequest,
    workspace: Workspace,
    *,
    revision_before: int,
    document_id: str,
    record: Mapping[str, object],
) -> ExecutorResult:
    refs = [document_ref(document_id)]
    return ExecutorResult(
        executor_id=request.executor_id,
        capability_id=request.capability_id,
        unit_id=request.unit_id,
        workspace_revision_before=revision_before,
        workspace_revision_after=workspace.revision,
        artifact_refs=refs,
        applied_parents=dict(request.expected_parents),
        postcondition_hashes=parent_hashes(workspace, refs),
        output={
            # ``category_assigned_by`` is reported for the same reason the type
            # half reports its assigner: an auditor deciding while the run was in
            # flight leaves their answer standing, and the receipt has to say so.
            "status": "committed",
            "document_id": document_id,
            "category": str(record.get("category") or ""),
            "assigned_by": str(record.get("category_assigned_by") or ""),
            "confidence": str(record.get("category_confidence") or ""),
        },
    )


def execute_document_category(
    request: ExecutorRequest, raw_target: object
) -> ExecutorResult:
    """Commit what this engagement holds one document as.

    The commit writes the sidecar and mirrors the value onto the document entry,
    both inside one ``mutate()``. The entry write is why this capability is
    serialized: it lands on the shared ``documents`` collection, and two units
    committing at once would race on it.
    """

    if not isinstance(raw_target, DocumentCategoryExecutorTarget):
        raise WorkspaceError("Unsupported document category target.")
    proposal = request.proposal
    if not isinstance(proposal, Mapping):
        raise WorkspaceError("Document category requires a proposal.")
    value = str(proposal.get("category") or "")
    if not value:
        raise WorkspaceError("Document category proposal names no category.")
    target = raw_target
    state: dict[str, object] = {}

    def commit(fresh: Workspace) -> dict:
        state["revision_before"] = fresh.revision
        return document_classification.assign_category(
            fresh,
            target.document_id,
            value,
            assigned_by="model",
            confidence=str(proposal.get("confidence") or "medium"),
            rationale=str(proposal.get("rationale") or ""),
            agent_run_id=target.run_id,
            unit_id=request.unit_id,
        )

    committed = mutate(
        target.workspace,
        commit,
        expected_parents=request.expected_parents,
    )
    target.workspace = committed.workspace
    return _category_result(
        request,
        committed.workspace,
        revision_before=int(state["revision_before"]),
        document_id=target.document_id,
        record=dict(committed.value),
    )


def reconcile_document_category(
    request: ExecutorRequest,
    raw_target: object,
) -> ExecutorReconciliation:
    """Classify an interrupted category commit.

    This commit touches the document entry, so the parent hash *does* move when
    it lands — which makes parent equality say "nothing was written here", not
    "the commit never ran": something else could have changed the document. The
    sidecar's own provenance is what settles it, exactly as for the type half.

    An auditor's category reconciles as applied whatever this unit proposed. The
    commit path refuses to overwrite one, so the unit's outcome is that their
    decision stands.
    """

    if not isinstance(raw_target, DocumentCategoryExecutorTarget):
        raise WorkspaceError("Unsupported document category target.")
    target = raw_target
    current = Workspace(target.workspace.root)
    record = document_classification.classification(current, target.document_id)
    by = str(record.get("category_assigned_by") or "")
    applied = by == "auditor" or (
        str(record.get("category_unit_id") or "") == request.unit_id
        and str(record.get("category_agent_run_id") or "") == target.run_id
    )
    if not applied:
        parent_ref = document_ref(target.document_id)
        actual = parent_hashes(current, [parent_ref])[parent_ref]
        expected = request.expected_parents.get(parent_ref)
        if actual != expected:
            return ExecutorReconciliation(
                "conflict",
                reason=str(
                    ParentConflict(parent_ref, str(expected), actual, current.revision)
                ),
            )
        return ExecutorReconciliation("not_applied")
    target.workspace = current
    return ExecutorReconciliation(
        "already_applied",
        result=_category_result(
            request,
            current,
            revision_before=max(request.expected_revision, current.revision - 1),
            document_id=target.document_id,
            record=record,
        ),
        reason="This run's document category already holds.",
    )


CATEGORY_EXECUTOR = ExecutorDefinition(
    executor_id=CATEGORY_EXECUTOR_ID,
    concurrency=ExecutorConcurrency("parent_hashes"),
    implementation=execute_document_category,
    reconciler=reconcile_document_category,
)

EXECUTORS.register(CATEGORY_EXECUTOR)


# --------------------------------------------------------------------------- #
# document type classification
# --------------------------------------------------------------------------- #
@dataclass
class DocumentClassificationExecutorTarget:
    """Mutable target for one document's type assignment."""

    workspace: Workspace
    run_id: str
    document_id: str
    catalog_sha1: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.workspace, Workspace):
            raise ValueError("Document classification target requires a Workspace.")
        for field_name in ("run_id", "document_id"):
            value = str(getattr(self, field_name) or "").strip()
            if not value:
                raise ValueError(
                    f"Document classification target requires a {field_name}."
                )
            setattr(self, field_name, value)


def execute_document_classification(
    request: ExecutorRequest, raw_target: object
) -> ExecutorResult:
    """Commit one document's type under the document's own parent guard.

    The assignment is written with ``assigned_by="model"``, which is what makes
    it revisable by a later rerun — and what makes it *unable* to overwrite an
    auditor's retyping. That rule lives in ``document_classification.assign``
    rather than here, so the same guarantee holds however the assignment is
    reached.
    """

    if not isinstance(raw_target, DocumentClassificationExecutorTarget):
        raise WorkspaceError("Unsupported document classification target.")
    proposal = request.proposal
    if not isinstance(proposal, Mapping):
        raise WorkspaceError("Document classification requires a proposal.")
    document_type = str(proposal.get("document_type") or "")
    if not document_type:
        raise WorkspaceError("Document classification proposal names no document type.")
    target = raw_target
    state: dict[str, object] = {}

    def commit(fresh: Workspace) -> dict:
        state["revision_before"] = fresh.revision
        return document_classification.assign(
            fresh,
            target.document_id,
            document_type,
            assigned_by="model",
            confidence=str(proposal.get("confidence") or "medium"),
            rationale=str(proposal.get("rationale") or ""),
            other_label=str(proposal.get("document_type_other") or ""),
            agent_run_id=target.run_id,
            unit_id=request.unit_id,
            catalog_sha1=target.catalog_sha1,
        )

    committed = mutate(
        target.workspace,
        commit,
        expected_parents=request.expected_parents,
    )
    target.workspace = committed.workspace
    return _classification_result(
        request,
        committed.workspace,
        revision_before=int(state["revision_before"]),
        document_id=target.document_id,
        record=dict(committed.value),
    )


def _classification_result(
    request: ExecutorRequest,
    workspace: Workspace,
    *,
    revision_before: int,
    document_id: str,
    record: Mapping[str, object],
) -> ExecutorResult:
    refs = [document_ref(document_id)]
    return ExecutorResult(
        executor_id=request.executor_id,
        capability_id=request.capability_id,
        unit_id=request.unit_id,
        workspace_revision_before=revision_before,
        workspace_revision_after=workspace.revision,
        artifact_refs=refs,
        applied_parents=dict(request.expected_parents),
        postcondition_hashes=parent_hashes(workspace, refs),
        output={
            # ``assigned_by`` is reported because it may not be what this unit
            # asked for: an auditor retyping while the run was in flight leaves
            # their decision standing, and the receipt has to show that.
            "status": "committed",
            "document_id": document_id,
            "document_type": str(record.get("document_type") or ""),
            "assigned_by": str(record.get("assigned_by") or ""),
            "confidence": str(record.get("confidence") or ""),
        },
    )


def reconcile_document_classification(
    request: ExecutorRequest,
    raw_target: object,
) -> ExecutorReconciliation:
    """Classify an interrupted type-assignment commit.

    The assignment lands in a sidecar, so — as with a generated analysis —
    parent equality cannot prove the commit never ran. The sidecar's own identity
    does: an assignment carrying this run and this unit proves it applied.

    An auditor assignment is neither applied nor appliable, and reporting it as
    ``already_applied`` was wrong twice over: a receipt has to name a revision
    this unit advanced, and nothing advanced, so the result raised the
    executor's own invariant — the whole ``documents.types_classified`` stage
    then failed and took every dependent stage with it. It is reported the way
    the memorandum reports the same situation: a recognized conflict the binder
    settles as a skip, because the auditor's decision stands and re-running
    would only reconfirm it.
    """

    if not isinstance(raw_target, DocumentClassificationExecutorTarget):
        raise WorkspaceError("Unsupported document classification target.")
    target = raw_target
    parent_ref = document_ref(target.document_id)
    current = Workspace(target.workspace.root)
    actual = parent_hashes(current, [parent_ref])[parent_ref]
    expected = request.expected_parents.get(parent_ref)
    if actual != expected:
        return ExecutorReconciliation(
            "conflict",
            reason=str(
                ParentConflict(parent_ref, str(expected), actual, current.revision)
            ),
        )
    record = document_classification.classification(current, target.document_id)
    by = str(record.get("assigned_by") or "")
    if by == "auditor":
        return ExecutorReconciliation("conflict", reason=DOCUMENT_TYPE_PRESERVED)
    if (
        str(record.get("unit_id") or "") != request.unit_id
        or str(record.get("agent_run_id") or "") != target.run_id
    ):
        return ExecutorReconciliation("not_applied")
    target.workspace = current
    return ExecutorReconciliation(
        "already_applied",
        result=_classification_result(
            request,
            current,
            revision_before=max(request.expected_revision, current.revision - 1),
            document_id=target.document_id,
            record=record,
        ),
        reason="This run's document type already holds.",
    )


CLASSIFICATION_EXECUTOR = ExecutorDefinition(
    executor_id=CLASSIFICATION_EXECUTOR_ID,
    concurrency=ExecutorConcurrency("parent_hashes"),
    implementation=execute_document_classification,
    reconciler=reconcile_document_classification,
)

EXECUTORS.register(CLASSIFICATION_EXECUTOR)


# --------------------------------------------------------------------------- #
# document schema freeze
# --------------------------------------------------------------------------- #
def schema_ref(document_type: str) -> str:
    return f"document_schema:{document_type}"


def _schema_result(
    request: ExecutorRequest,
    workspace: Workspace,
    *,
    revision_before: int,
    record: Mapping[str, object],
    readings_stamped: int | None = None,
) -> ExecutorResult:
    ref = schema_ref(str(record.get("document_type") or ""))
    return ExecutorResult(
        executor_id=request.executor_id,
        capability_id=request.capability_id,
        unit_id=request.unit_id,
        workspace_revision_before=revision_before,
        workspace_revision_after=workspace.revision,
        artifact_refs=[ref],
        applied_parents=dict(request.expected_parents),
        # A schema lives in a side store, so ``parent_hashes`` — which projects
        # workspace artifacts — has nothing to say about it. Its own content hash
        # is the honest postcondition: after this commit, the schema for this
        # type is exactly this. Restated as sha1 because the receipt contract
        # takes that shape.
        postcondition_hashes={
            ref: hashlib.sha1(
                str(record.get("schema_hash") or "").encode("utf-8")
            ).hexdigest()
        },
        output={
            "status": "committed",
            "document_type": str(record.get("document_type") or ""),
            "schema_version": record.get("schema_version"),
            "schema_hash": str(record.get("schema_hash") or ""),
            "fields": len(list(record.get("fields") or [])),
            "held_fields": [dict(item) for item in record.get("held_fields") or []],
            # Both are how a reader tells a corroborated schema from a guess.
            "low_confidence": bool(record.get("low_confidence")),
            "reconciled": bool(record.get("reconciled")),
            # How many readings this stamp turned into evidence. Absent for the
            # freeze, which stamps nothing.
            **(
                {"readings_stamped": int(readings_stamped)}
                if readings_stamped is not None
                else {}
            ),
        },
    )




@dataclass
class DocumentReadExecutorTarget:
    """Mutable target for one evidence document's whole-document reading."""

    workspace: Workspace
    run_id: str
    document_id: str
    document_type: str
    extracted: Mapping[str, object] = field(default_factory=dict)
    action: str = "analyze"
    #: A frozen master reports what it cannot take rather than applying it. That
    #: is ``refresh``'s job: do the common repair, and recognize the case it
    #: cannot handle instead of reading the document a second time under the same
    #: blind spot. Every other mode lets the master grow, which is the ordinary
    #: path and therefore the default.
    vocabulary_mode: str = "accumulate"
    #: Page number -> origin ("extracted_text" or "model_transcript") so citations
    #: landing on model-transcribed pages are stamped with provenance.
    page_origins: Mapping[int, str] = field(default_factory=dict)
    #: Physical page numbers supplied to this reading (defaults to all pages in
    #: ``extracted``; narrowed for a sub-document's page range).
    supplied_pages: Sequence[int] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.workspace, Workspace):
            raise ValueError("Document read target requires a Workspace.")
        for field_name in ("run_id", "document_id", "document_type"):
            value = str(getattr(self, field_name) or "").strip()
            if not value:
                raise ValueError(f"Document read target requires a {field_name}.")
            setattr(self, field_name, value)
        if self.vocabulary_mode not in document_capabilities.VOCABULARY_MODES:
            raise ValueError(
                "Document read vocabulary_mode must be frozen or rebuild."
            )
        if not isinstance(self.extracted, Mapping) or not (
            self.extracted.get("pages")
        ):
            raise ValueError("Document read target requires an extraction payload.")


def _page_origins_from_extracted(extracted: Mapping[str, object]) -> dict[int, str]:
    origins: dict[int, str] = {}
    for page in extracted.get("pages") or []:
        if not isinstance(page, Mapping):
            continue
        page_no = int(page.get("page") or 0)
        if page_no < 1:
            continue
        _text, origin = document_service.page_effective_text(page)
        origins[page_no] = origin
    return origins


def _reading_payload(
    proposal: Mapping[str, object],
    master: Mapping[str, object],
    *,
    page_origins: Mapping[int, str] | None = None,
) -> dict:
    """Fold ``new_fields`` back onto the records they were filled on.

    The response contract splits a new field's *descriptor* from the records
    array because the ``fields`` enum is fixed when the call is made — a field
    the type does not carry yet cannot be named in it. Storage has no such
    split: a record is the fields it states, whichever call learned their names.
    So the value travels back onto its record here, and what reaches
    ``persist_analysis`` is the same record shape the corpus already consumes.
    """

    records = [
        {"fields": [dict(field) for field in record.get("fields") or []]}
        for record in proposal.get("records") or []
    ]
    document_fields = [
        dict(field) for field in proposal.get("document_fields") or []
    ]
    renames = {
        str(item.get("from")): str(item.get("to"))
        for item in proposal.get("renames") or []
    }
    for field in proposal.get("fields_for_records") or []:
        document_scope = str(field.get("scope") or "") == "document"
        for value in field.get("values") or []:
            stated = {
                "name": str(field.get("name")),
                "entry": value.get("entry"),
                "value": value.get("value"),
                "citation": value.get("citation"),
            }
            if document_scope:
                document_fields.append(stated)
                continue
            index = int(value.get("record") or 1) - 1
            if 0 <= index < len(records):
                records[index]["fields"].append(stated)
    # A renamed field's value travelled under the old name, because that is the
    # only name the enum offered. The master is renamed at commit and the stored
    # record has to follow in the same act, or the reading holds a value under a
    # name its own vocabulary no longer explains.
    for stored in [
        *document_fields,
        *(field for record in records for field in record["fields"]),
    ]:
        name = str(stored.get("name"))
        if name in renames:
            stored["name"] = renames[name]
    origin_map = {int(k): str(v) for k, v in (page_origins or {}).items()}
    citations: list[dict] = []
    used_transcript = False
    for raw in proposal.get("citations") or []:
        item = dict(raw)
        page_no = int(item.get("page") or 0)
        if origin_map.get(page_no) == "model_transcript":
            item["evidence_kind"] = "model_generated_transcription"
            item["auditor_confirmed"] = False
            used_transcript = True
        citations.append(item)
    return {
        "analysis_profile": "structured",
        # What the document states once, kept as read so the summary can show
        # it once; and the records with it folded in front of each one's own
        # fields, so every line stands alone wherever a record is read — the
        # population, the cycle linker, the sampler, the chat's record reader.
        # Folding here rather than in each of those is what lets none of them
        # learn that a header exists.
        "document_fields": document_fields,
        "records": [
            {"fields": [*(dict(field) for field in document_fields), *record["fields"]]}
            for record in records
        ],
        "own_records": records,
        "citations": citations,
        "audit_notes": [str(item) for item in proposal.get("audit_notes") or []],
        **({"vision_used": True} if used_transcript else {}),
    }


def read_ref(document_id: str) -> str:
    return analysis_ref(document_id)


def _evidence_reading_coverage(
    extracted: Mapping[str, object],
    payload: Mapping[str, object],
    supplied_pages: Sequence[int] = (),
) -> dict:
    """Compute evidence-reading coverage from pages that actually produced cited fields.

    A supplied non-blank page whose text or image produced no cited stated
    value is recorded as omitted with reason ``supplied_not_read`` and marks
    the reading ``partial``, preventing multi-page packs or mixed-scan vouchers
    from falsely reporting unread pages as analysed.
    """
    blank_pages = {
        int(page.get("page") or 0)
        for page in extracted.get("pages") or []
        if isinstance(page, Mapping) and document_service.page_is_blank_transcript(page)
    }
    if supplied_pages:
        all_pages = sorted(
            {
                int(page_no)
                for page_no in supplied_pages
                if int(page_no) >= 1 and int(page_no) not in blank_pages
            }
        )
    else:
        all_pages = sorted(
            {
                int(page.get("page") or 0)
                for page in extracted.get("pages") or []
                if isinstance(page, Mapping)
                and int(page.get("page") or 0) >= 1
                and int(page.get("page") or 0) not in blank_pages
            }
        )

    citation_page_by_id: dict[str, int] = {}
    for citation in payload.get("citations") or []:
        if not isinstance(citation, Mapping):
            continue
        cid = str(citation.get("id") or "").strip()
        page_no = int(citation.get("page") or 0)
        if cid and page_no >= 1:
            citation_page_by_id[cid] = page_no

    cited_pages: set[int] = set()
    for field_entry in [
        *(payload.get("document_fields") or []),
        *(
            item
            for record in payload.get("records") or []
            if isinstance(record, Mapping)
            for item in record.get("fields") or []
        ),
    ]:
        if not isinstance(field_entry, Mapping):
            continue
        cid = str(field_entry.get("citation") or "").strip()
        page_no = citation_page_by_id.get(cid, 0)
        if page_no >= 1:
            cited_pages.add(page_no)

    if not cited_pages and citation_page_by_id:
        cited_pages = {p for p in citation_page_by_id.values() if p >= 1}

    analyzed_pages = sorted(
        (set(all_pages) & cited_pages) if all_pages else cited_pages
    )
    omitted_pages = sorted(p for p in all_pages if p not in cited_pages)
    omissions = [
        {"page": page_no, "reason": SUPPLIED_NOT_READ}
        for page_no in omitted_pages
    ]
    return {
        "state": "partial" if omitted_pages else "complete",
        "analyzed_pages": analyzed_pages,
        "omitted_pages": omitted_pages,
        "omissions": omissions,
        "reason": "partial_coverage" if omitted_pages else None,
    }


def _read_result(
    request: ExecutorRequest,
    workspace: Workspace,
    *,
    revision_before: int,
    document_id: str,
    artifact: Mapping[str, object],
    master: Mapping[str, object],
    refused: Sequence[Mapping[str, object]] = (),
) -> ExecutorResult:
    refs = [analysis_ref(document_id)]
    return ExecutorResult(
        executor_id=request.executor_id,
        capability_id=request.capability_id,
        unit_id=request.unit_id,
        workspace_revision_before=revision_before,
        workspace_revision_after=workspace.revision,
        artifact_refs=refs,
        applied_parents=dict(request.expected_parents),
        postcondition_hashes=parent_hashes(workspace, refs),
        output={
            "status": "committed",
            "document_id": document_id,
            "document_type": str(master.get("document_type") or ""),
            "analysis_id": str(artifact.get("id") or ""),
            "content_sha1": str(artifact.get("content_sha1") or ""),
            "records": len(list(artifact.get("records") or [])),
            "citations": len(list(artifact.get("citations") or [])),
            "coverage": dict(artifact.get("coverage") or {}),
            # What the vocabulary now is, and how much of it this document was
            # the first to state. Both are what a reader needs to tell an
            # accumulating master from a drifting one.
            "master_ref": str(master.get("master_ref") or ""),
            "master_fields": len(list(master.get("fields") or [])),
            "documents_read": len(list(master.get("documents_read") or [])),
            "renames": len(list(master.get("renames") or [])),
            # A frozen master's refusals. Empty on the ordinary path; on a
            # ``refresh`` these name what the re-read wanted to add and could
            # not, which is the case the cheap action exists to recognize.
            "refused_fields": [dict(item) for item in refused],
        },
    )


def execute_document_read(
    request: ExecutorRequest, raw_target: object
) -> ExecutorResult:
    """Commit one evidence document's reading and its type's master together.

    **One mutate.** The reading commits three things — the analysis artifact,
    the master update, and the ``documents_read`` append that assigns this
    document's ``introduced_at`` — and they have to land together. A partial
    write leaves indices that no longer describe what any document was asked,
    which does not fail; it makes the late-field sweep run over the wrong set,
    silently.

    The artifact carries a ``master_ref`` and no ``schema_ref``. It cannot carry
    one: the version it would name does not exist until every document of the
    type has been read. Until the stamp adds one, this is a reading and not yet
    evidence — which is exactly why nothing goes stale mid-run, and why a
    re-derivation orphaning sixty-five completed extractions is structurally
    impossible here rather than merely unlikely.
    """

    if not isinstance(raw_target, DocumentReadExecutorTarget):
        raise WorkspaceError("Unsupported document read target.")
    target = raw_target
    proposal = request.proposal
    if not isinstance(proposal, Mapping):
        raise WorkspaceError("Document read requires a proposal.")
    parent_ref = document_ref(target.document_id)
    if set(request.expected_parents) != {parent_ref}:
        raise WorkspaceError(
            "Document read executor requires exactly its document parent hash."
        )

    declared = [dict(item) for item in proposal.get("new_fields") or []]
    renames = [dict(item) for item in proposal.get("renames") or []]
    frozen = target.vocabulary_mode == "frozen"
    # A frozen master takes no addition and no rename. Reporting rather than
    # dropping is the whole value of the refusal: a refresh is asked for because
    # something looks wrong, and the master having no place for what this
    # document states is one of the things that can be wrong.
    applied = [] if frozen else declared
    applied_renames = [] if frozen else renames
    refused = [
        {
            "name": str(item.get("name")),
            "reason": str(item.get("reason") or ""),
            "action": "revise_vocabulary",
        }
        for item in (declared + [{"name": item.get("to"), "reason": item.get("reason")} for item in renames])
    ] if frozen else []

    state: dict[str, object] = {}

    def commit(fresh: Workspace) -> dict:
        state["revision_before"] = fresh.revision
        document = next(
            (
                item
                for item in fresh.documents
                if str(item.get("id")) == target.document_id
            ),
            None,
        )
        if document is None:
            raise WorkspaceError(f"Document '{target.document_id}' not found.")
        # Name -> the highest entry this document reached for it. The entry is
        # what widens a field's cardinality, so it has to survive the trip from
        # the reading to the master rather than being flattened to a name set.
        stated: dict[str, int] = {}
        for field in [
            *(proposal.get("document_fields") or []),
            *(
                field
                for record in proposal.get("records") or []
                for field in record.get("fields") or []
            ),
        ]:
            name = str(field.get("name"))
            stated[name] = max(stated.get(name, 1), int(field.get("entry") or 1))
        master = document_masters.apply_reading(
            fresh,
            target.document_type,
            document_id=target.document_id,
            new_fields=applied,
            renames=applied_renames,
            filled=stated,
        )
        origins = (
            dict(target.page_origins)
            if target.page_origins
            else _page_origins_from_extracted(target.extracted)
        )
        payload = _reading_payload(
            {
                **dict(proposal),
                "fields_for_records": applied,
                "renames": applied_renames,
            },
            master,
            page_origins=origins,
        )
        payload["master_ref"] = str(master.get("master_ref") or "")
        payload["master_type"] = target.document_type
        own_records = payload.pop("own_records")
        # A header only means something above several records; over one it would
        # split a single transaction's facts across two headings.
        payload["summary_markdown"] = (
            document_analysis.render_structured_summary(
                own_records, document_fields=payload["document_fields"]
            )
            if len(own_records) > 1
            else document_analysis.render_structured_summary(payload["records"])
        )
        payload["summary_origin"] = "structured_evidence"
        # The renderer consolidates *analyses*, each carrying its own
        # ``audit_notes``. A whole-document read is one analysis, so it is wrapped
        # rather than passed as the bare list of notes.
        payload["audit_notes_markdown"] = (
            document_analysis.render_structured_audit_notes(
                [{"audit_notes": payload["audit_notes"]}]
            )
        )
        coverage = _evidence_reading_coverage(
            target.extracted,
            payload,
            supplied_pages=target.supplied_pages,
        )
        document_analysis.persist_analysis(
            fresh,
            document,
            dict(target.extracted),
            payload,
            provider=None,
            model=None,
            action=target.action,
            coverage=coverage,
            agent_run_id=target.run_id,
            unit_id=request.unit_id,
            provenance=artifact_provenance.stamp(request, run_id=target.run_id),
        )
        state["master"] = master
        return document_analysis.generated_record(fresh, target.document_id) or {}

    committed = mutate(
        target.workspace,
        commit,
        expected_parents=request.expected_parents,
    )
    target.workspace = committed.workspace
    return _read_result(
        request,
        committed.workspace,
        revision_before=int(state["revision_before"]),
        document_id=target.document_id,
        artifact=dict(committed.value),
        master=dict(state.get("master") or {}),
        refused=refused,
    )


def reconcile_document_read(
    request: ExecutorRequest,
    raw_target: object,
) -> ExecutorReconciliation:
    """Classify an interrupted reading.

    **The reading's own identity settles it, not the master's membership.** The
    master says a document of this type was read; it does not say *by whom*, and
    the two answers differ exactly where it matters. A forced ``refresh`` re-asks
    a question whose earlier answer is still on disk, and reading membership as
    proof reported every one of those as already-applied — a run that paid for
    twelve model turns, discarded all twelve readings, and, because a
    reconciliation publishes no revision, could not even describe what it had
    done without violating the receipt contract.

    So the same proof ``reconcile_document_analysis`` uses: the stored artifact
    carries this run's id and this unit's id, which only the commit this call is
    replacing could have written. Anything else — a previous run's reading, a
    reading of a different unit — is ``not_applied``, and the executor commits
    the reading it was given. Folding a document into the master twice is what
    made that unsafe and no longer does: ``apply_reading`` counts a document
    once, so a re-read restates its contribution rather than doubling it.
    """

    if not isinstance(raw_target, DocumentReadExecutorTarget):
        raise WorkspaceError("Unsupported document read target.")
    target = raw_target
    current = Workspace(target.workspace.root)
    if not document_masters.has_read(
        current, target.document_type, target.document_id
    ):
        return ExecutorReconciliation("not_applied")
    artifact = document_analysis.generated_record(current, target.document_id)
    if artifact is None:
        return ExecutorReconciliation("not_applied")
    if (
        str(artifact.get("agent_run_id") or "") != target.run_id
        or str(artifact.get("unit_id") or "") != request.unit_id
    ):
        return ExecutorReconciliation("not_applied")
    target.workspace = current
    return ExecutorReconciliation(
        "already_applied",
        result=_read_result(
            request,
            current,
            revision_before=current.revision,
            document_id=target.document_id,
            artifact=dict(artifact),
            master=document_masters.master(current, target.document_type),
        ),
        reason="This run's reading of the document already holds.",
    )


@dataclass
class DocumentStampExecutorTarget:
    """Mutable target for one type's schema stamp."""

    workspace: Workspace
    run_id: str
    document_type: str

    def __post_init__(self) -> None:
        if not isinstance(self.workspace, Workspace):
            raise ValueError("Document stamp target requires a Workspace.")
        for field_name in ("run_id", "document_type"):
            value = str(getattr(self, field_name) or "").strip()
            if not value:
                raise ValueError(f"Document stamp target requires a {field_name}.")
            setattr(self, field_name, value)


def execute_document_stamp(
    request: ExecutorRequest, raw_target: object
) -> ExecutorResult:
    """Write one finished master into a schema and back-stamp its readings.

    No model turn. The stamped version is provenance, not a contract: *this is
    the vocabulary that emerged from reading these N documents.* It is written
    once per type per run, which is what leaves the staleness family nothing to
    fire on mid-run.
    """

    if not isinstance(raw_target, DocumentStampExecutorTarget):
        raise WorkspaceError("Unsupported document stamp target.")
    target = raw_target
    state: dict[str, object] = {}

    def commit(fresh: Workspace) -> dict:
        state["revision_before"] = fresh.revision
        master = document_masters.master(fresh, target.document_type)
        fields = document_masters.schema_fields(master)
        if not fields:
            raise WorkspaceError(
                f"'{target.document_type}' has no master to stamp; its documents "
                "were never read."
            )
        prior = document_schemas.load_schema(fresh, target.document_type)
        accepted_fields, held_entries = document_schemas.partition_candidate_fields(
            fresh, target.document_type, master, prior=prior
        )
        read = [str(value) for value in master.get("documents_read") or []]
        record = document_schemas.save_schema(
            fresh,
            target.document_type,
            accepted_fields,
            derived_from=read,
            reconciled=bool(master.get("renames")),
            # Not because a two-sample agreement check could not run — there is
            # no such check. It means one document's phrasing is this type's
            # entire vocabulary, which is the same warning the live 4a run
            # produced when ``fx_contract`` induced 29 fields from one document.
            low_confidence=len(read) < 2,
            held_fields=held_entries,
            provenance=artifact_provenance.stamp(request, run_id=target.run_id),
        )
        stamp = {
            "document_type": record["document_type"],
            "schema_version": record["schema_version"],
            "schema_hash": record["schema_hash"],
        }
        # Until this lands, a reading is a reading. Back-stamping is what turns
        # the type's readings into evidence, and it moves no content: the
        # artifact's ``content_sha1`` covers what the document states and
        # deliberately not which vocabulary version names it.
        for document_id in read:
            document_analysis.stamp_schema_ref(fresh, document_id, stamp)
        state["stamped"] = len(read)
        return record

    committed = mutate(
        target.workspace,
        commit,
        expected_parents=request.expected_parents,
    )
    target.workspace = committed.workspace
    return _schema_result(
        request,
        committed.workspace,
        revision_before=int(state["revision_before"]),
        record=dict(committed.value),
        readings_stamped=int(state.get("stamped") or 0),
    )


def reconcile_document_stamp(
    request: ExecutorRequest,
    raw_target: object,
) -> ExecutorReconciliation:
    """Classify an interrupted stamp.

    The stamp commits two things and both have to be proven. The schema store is
    content-addressed, so a stored schema whose hash equals what this master
    would produce *is* this commit's first half. The second half is the
    back-stamp, and a matching schema hash says nothing about it: a forced
    re-read replaces every reading of the type under a vocabulary that did not
    move, so the schema is byte-identical while none of the readings it belongs
    to carry it. Reported as already-applied, the type finished its stamp with no
    usable evidence under it.

    So the readings are checked too, and where any is unstamped the executor
    runs — which costs nothing it would not otherwise cost, because
    ``save_schema`` is a no-op when the meaning has not moved and back-stamping
    writes the same reference onto the readings that already hold it.
    """

    if not isinstance(raw_target, DocumentStampExecutorTarget):
        raise WorkspaceError("Unsupported document stamp target.")
    target = raw_target
    current = Workspace(target.workspace.root)
    stored = document_schemas.load_schema(current, target.document_type)
    if stored is None:
        return ExecutorReconciliation("not_applied")
    master = document_masters.master(current, target.document_type)
    fields = document_masters.schema_fields(master)
    if not fields:
        return ExecutorReconciliation("not_applied")
    accepted_fields, held_entries = document_schemas.partition_candidate_fields(
        current, target.document_type, master, prior=stored
    )
    expected = document_schemas.canonical_sha256(
        document_schemas.meaning(target.document_type, accepted_fields)
    )
    if str(stored.get("schema_hash") or "") != expected:
        return ExecutorReconciliation("not_applied")
    if document_schemas.held_signature(stored.get("held_fields")) != document_schemas.held_signature(held_entries):
        return ExecutorReconciliation("not_applied")
    for document_id in master.get("documents_read") or []:
        record = document_analysis.generated_record(current, str(document_id))
        if record is None or not document_schemas.is_current_for(
            current, record.get("schema_ref"), target.document_type
        ):
            return ExecutorReconciliation("not_applied")
    target.workspace = current
    return ExecutorReconciliation(
        "already_applied",
        result=_schema_result(
            request,
            current,
            revision_before=current.revision,
            record=stored,
        ),
        reason="This type's schema and every reading under it already hold.",
    )


READ_EXECUTOR = ExecutorDefinition(
    executor_id=READ_EXECUTOR_ID,
    concurrency=ExecutorConcurrency("parent_hashes"),
    implementation=execute_document_read,
    reconciler=reconcile_document_read,
)

EXECUTORS.register(READ_EXECUTOR)


STAMP_EXECUTOR = ExecutorDefinition(
    executor_id=STAMP_EXECUTOR_ID,
    concurrency=ExecutorConcurrency("parent_hashes"),
    implementation=execute_document_stamp,
    reconciler=reconcile_document_stamp,
)

EXECUTORS.register(STAMP_EXECUTOR)


# --------------------------------------------------------------------------- #
# documents.pages_transcribed
# --------------------------------------------------------------------------- #
@dataclass
class DocumentTranscriptExecutorTarget:
    """Mutable target for one page's intake transcription commit."""

    workspace: Workspace
    run_id: str
    document_id: str
    page: int
    model: str = ""
    profile_hash: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.workspace, Workspace):
            raise ValueError("Document transcript target requires a Workspace.")
        for field_name in ("run_id", "document_id"):
            value = str(getattr(self, field_name) or "").strip()
            if not value:
                raise ValueError(f"Document transcript target requires a {field_name}.")
            setattr(self, field_name, value)
        self.page = int(self.page)
        if self.page < 1:
            raise ValueError("Document transcript target requires a positive page number.")


def _validated_transcript(
    request: ExecutorRequest, target: object
) -> tuple[DocumentTranscriptExecutorTarget, dict]:
    if not isinstance(target, DocumentTranscriptExecutorTarget):
        raise WorkspaceError(
            "Document transcript executor requires a DocumentTranscriptExecutorTarget."
        )
    parent_ref = document_ref(target.document_id)
    if set(request.expected_parents) != {parent_ref}:
        raise WorkspaceError(
            "Document transcript executor requires exactly its document parent hash."
        )
    blank = bool(request.proposal.get("blank_page"))
    markdown = str(request.proposal.get("transcription_markdown") or "").strip()
    if not markdown and not blank:
        raise WorkspaceError("The accepted page transcription is blank.")
    page = int(request.proposal.get("page") or target.page)
    if page != target.page:
        raise WorkspaceError("The accepted page transcription targets a different page.")
    return target, {
        "markdown": "" if blank and not markdown else markdown,
        **({"blank": True} if blank and not markdown else {}),
        "model": str(target.model or ""),
        "profile_hash": str(target.profile_hash or ""),
        "prepared_media_set_hash": str(
            request.proposal.get("prepared_media_set_hash") or ""
        ),
        "agent_run_id": target.run_id,
        "unit_id": str(request.unit_id or ""),
    }


def _transcript_result(
    request: ExecutorRequest,
    workspace: Workspace,
    *,
    revision_before: int,
    document_id: str,
    page: int,
    markdown: str,
    blank: bool = False,
) -> ExecutorResult:
    ref = f"document_transcript:{document_id}:{page}"
    digest_source = "blank" if blank and not markdown else markdown
    sha1_digest = hashlib.sha1(digest_source.encode("utf-8")).hexdigest()
    sha256_digest = _sha256_text(digest_source)
    return ExecutorResult(
        executor_id=request.executor_id,
        capability_id=request.capability_id,
        unit_id=request.unit_id,
        workspace_revision_before=revision_before,
        workspace_revision_after=workspace.revision,
        artifact_refs=[ref],
        applied_parents=dict(request.expected_parents),
        postcondition_hashes={ref: sha1_digest},
        output={
            "status": "committed",
            "document_id": document_id,
            "page": page,
            "blank": bool(blank and not markdown),
            "characters": len(markdown),
            "markdown_sha256": sha256_digest,
        },
    )


def execute_document_transcript(
    request: ExecutorRequest, raw_target: object
) -> ExecutorResult:
    """Persist one page transcript into ``Documents/.extracted/<id>.json``.

    Commits through ``mutate`` under the document's material parent guard so a
    concurrent replacement of the source file is rejected as a parent conflict
    and each committed page publishes a fresh workspace revision for its
    receipt. Parallel sibling pages mutate disjoint page entries inside
    ``save_page_transcript`` under ``document_lock``.
    """
    target, record = _validated_transcript(request, raw_target)
    state: dict[str, object] = {}

    def commit(fresh: Workspace) -> dict:
        state["revision_before"] = fresh.revision
        document = next(
            (
                item
                for item in fresh.documents
                if str(item.get("id")) == target.document_id
            ),
            None,
        )
        if document is None:
            raise WorkspaceError(f"Document '{target.document_id}' not found.")
        document_service.save_page_transcript(
            fresh, target.document_id, target.page, record
        )
        return record

    committed = mutate(
        target.workspace,
        commit,
        expected_parents=request.expected_parents,
    )
    target.workspace = committed.workspace
    return _transcript_result(
        request,
        committed.workspace,
        revision_before=int(state["revision_before"]),
        document_id=target.document_id,
        page=target.page,
        markdown=record["markdown"],
        blank=bool(record.get("blank")),
    )


def reconcile_document_transcript(
    request: ExecutorRequest, raw_target: object
) -> ExecutorReconciliation:
    """Prove whether this page transcript already landed on disk."""
    target, record = _validated_transcript(request, raw_target)
    current = Workspace(target.workspace.root)
    extracted = document_service.cached_extraction(current, target.document_id)
    if extracted is None:
        return ExecutorReconciliation("not_applied")
    page_entry = next(
        (
            item
            for item in extracted.get("pages") or []
            if int(item.get("page") or 0) == target.page
        ),
        None,
    )
    stored = (page_entry or {}).get("transcript")
    if (
        isinstance(stored, Mapping)
        and str(stored.get("agent_run_id") or "") == target.run_id
        and str(stored.get("unit_id") or "") == str(request.unit_id or "")
        and str(stored.get("markdown") or "").strip() == record["markdown"]
        and bool(stored.get("blank")) == bool(record.get("blank"))
    ):
        target.workspace = current
        return ExecutorReconciliation(
            "already_applied",
            result=_transcript_result(
                request,
                current,
                revision_before=current.revision,
                document_id=target.document_id,
                page=target.page,
                markdown=record["markdown"],
                blank=bool(record.get("blank")),
            ),
            reason="This page's transcription already landed on disk.",
        )
    return ExecutorReconciliation("not_applied")


TRANSCRIPT_EXECUTOR = ExecutorDefinition(
    executor_id=TRANSCRIPT_EXECUTOR_ID,
    concurrency=ExecutorConcurrency("parent_hashes"),
    implementation=execute_document_transcript,
    reconciler=reconcile_document_transcript,
)

EXECUTORS.register(TRANSCRIPT_EXECUTOR)


# --------------------------------------------------------------------------- #
# documents.section_note (Stage F / 3.3)
# --------------------------------------------------------------------------- #
@dataclass
class DocumentSectionNoteExecutorTarget:
    """Mutable target for one durable section note persisted under Documents/.analysis/<id>/sections/."""

    workspace: Workspace
    run_id: str
    document_id: str
    unit_text_sha: str
    chunk_id: str
    cache_key: str
    source_sha1: str
    worker_id: str
    worker_hash: str
    prompt_hash: str
    model_profile_hash: str
    model: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.workspace, Workspace):
            raise ValueError("Document section-note target requires a Workspace.")
        for field_name in (
            "run_id",
            "document_id",
            "unit_text_sha",
            "chunk_id",
            "cache_key",
            "source_sha1",
            "worker_id",
        ):
            value = str(getattr(self, field_name) or "").strip()
            if not value:
                raise ValueError(
                    f"Document section-note target requires a {field_name}."
                )
            setattr(self, field_name, value)


def _validated_section_note(
    request: ExecutorRequest, target: object
) -> tuple[DocumentSectionNoteExecutorTarget, dict]:
    if not isinstance(target, DocumentSectionNoteExecutorTarget):
        raise WorkspaceError(
            "Document section-note executor requires a DocumentSectionNoteExecutorTarget."
        )
    parent_ref = document_ref(target.document_id)
    if set(request.expected_parents) != {parent_ref}:
        raise WorkspaceError(
            "Document section-note executor requires exactly its document parent hash."
        )
    summary = str(request.proposal.get("summary_markdown") or "").strip()
    audit_notes = str(request.proposal.get("audit_notes_markdown") or "").strip()
    if not summary or not audit_notes:
        raise WorkspaceError("The accepted section note is incomplete.")
    citations = [
        _plain_json(citation)
        for citation in request.proposal.get("citations") or []
        if isinstance(citation, Mapping)
    ]
    has_transcript_citation = any(
        str(cit.get("evidence_kind") or "") == "model_generated_transcription"
        for cit in citations
        if isinstance(cit, Mapping)
    )
    record: dict[str, object] = {
        **_reading_fields(target.workspace, request.proposal),
        "schema_version": document_analysis.SECTION_NOTE_SCHEMA_VERSION,
        "document_id": target.document_id,
        "source_sha1": target.source_sha1,
        "chunk_id": target.chunk_id,
        "unit_text_sha": target.unit_text_sha,
        "cache_key": target.cache_key,
        "worker_id": target.worker_id,
        "worker_hash": target.worker_hash,
        "prompt_hash": target.prompt_hash,
        "model_profile_hash": target.model_profile_hash,
        "model": str(target.model or ""),
        "agent_run_id": target.run_id,
        "unit_id": str(request.unit_id or ""),
        "generated_at": document_service.utcnow(),
        "pages": [int(p) for p in request.proposal.get("pages") or []],
        "heading_path": [
            str(part)
            for part in request.proposal.get("heading_path") or []
            if str(part)
        ],
        "section_ids": [
            str(sid)
            for sid in request.proposal.get("section_ids") or []
            if str(sid)
        ],
        "section_titles": [
            str(t)
            for t in request.proposal.get("section_titles") or []
            if str(t)
        ],
        "modality": str(request.proposal.get("modality") or "text"),
        "analysis_profile": str(request.proposal.get("analysis_profile") or "standard"),
        "note_format": str(request.proposal.get("note_format") or "typed"),
        "purpose": str(request.proposal.get("purpose") or "").strip(),
        "requirements": _plain_json(request.proposal.get("requirements") or []),
        "defined_terms": _plain_json(request.proposal.get("defined_terms") or []),
        "roles": _plain_json(request.proposal.get("roles") or []),
        "cross_references": _plain_json(
            request.proposal.get("cross_references") or []
        ),
        "exceptions": _plain_json(request.proposal.get("exceptions") or []),
        "governance": _plain_json(request.proposal.get("governance") or {}),
        "notes": str(request.proposal.get("notes") or "").strip(),
        "summary_markdown": summary,
        "audit_notes_markdown": audit_notes,
        "derived_text_markdown": str(
            request.proposal.get("derived_text_markdown") or ""
        ).strip(),
        "citations": citations,
        **(
            {"auditor_confirmed": False}
            if has_transcript_citation
            else {}
        ),
        **(
            {"soft_size_warning": str(request.proposal["soft_size_warning"])}
            if request.proposal.get("soft_size_warning")
            else {}
        ),
    }
    return target, record


def _section_note_result(
    request: ExecutorRequest,
    workspace: Workspace,
    *,
    revision_before: int,
    document_id: str,
    unit_text_sha: str,
    cache_key: str,
    requirements_count: int,
    citations_count: int,
) -> ExecutorResult:
    ref = f"document_section_note:{document_id}:{unit_text_sha[:12]}"
    postcondition_sha1 = hashlib.sha1(cache_key.encode("utf-8")).hexdigest()
    return ExecutorResult(
        executor_id=request.executor_id,
        capability_id=request.capability_id,
        unit_id=request.unit_id,
        workspace_revision_before=revision_before,
        workspace_revision_after=workspace.revision,
        artifact_refs=[ref],
        applied_parents=dict(request.expected_parents),
        postcondition_hashes={ref: postcondition_sha1},
        output={
            "status": "committed",
            "document_id": document_id,
            "unit_text_sha": unit_text_sha,
            "cache_key": cache_key,
            "requirements": requirements_count,
            "citations": citations_count,
        },
    )


def execute_document_section_note(
    request: ExecutorRequest, raw_target: object
) -> ExecutorResult:
    """Persist one durable section note under ``Documents/.analysis/<id>/sections/``."""
    target, record = _validated_section_note(request, raw_target)
    state: dict[str, object] = {}

    def commit(fresh: Workspace) -> dict:
        state["revision_before"] = fresh.revision
        document = next(
            (
                item
                for item in fresh.documents
                if str(item.get("id")) == target.document_id
            ),
            None,
        )
        if document is None:
            raise WorkspaceError(f"Document '{target.document_id}' not found.")
        return document_analysis.save_section_note(fresh, target.document_id, record)

    committed = mutate(
        target.workspace,
        commit,
        expected_parents=request.expected_parents,
    )
    target.workspace = committed.workspace
    return _section_note_result(
        request,
        committed.workspace,
        revision_before=int(state["revision_before"]),
        document_id=target.document_id,
        unit_text_sha=target.unit_text_sha,
        cache_key=target.cache_key,
        requirements_count=len(record.get("requirements") or []),
        citations_count=len(record.get("citations") or []),
    )


def reconcile_document_section_note(
    request: ExecutorRequest, raw_target: object
) -> ExecutorReconciliation:
    """Prove whether this section note already landed on disk for this run."""
    target, record = _validated_section_note(request, raw_target)
    current = Workspace(target.workspace.root)
    stored = document_analysis.load_section_note(
        current,
        target.document_id,
        target.unit_text_sha,
        cache_key=target.cache_key,
        source_sha1=target.source_sha1,
    )
    if (
        isinstance(stored, Mapping)
        and str(stored.get("agent_run_id") or "") == target.run_id
        and str(stored.get("unit_id") or "") == str(request.unit_id or "")
    ):
        target.workspace = current
        return ExecutorReconciliation(
            "already_applied",
            result=_section_note_result(
                request,
                current,
                revision_before=current.revision,
                document_id=target.document_id,
                unit_text_sha=target.unit_text_sha,
                cache_key=target.cache_key,
                requirements_count=len(stored.get("requirements") or []),
                citations_count=len(stored.get("citations") or []),
            ),
            reason="This section note already landed on disk.",
        )
    return ExecutorReconciliation("not_applied")


SECTION_NOTE_EXECUTOR = ExecutorDefinition(
    executor_id=SECTION_NOTE_EXECUTOR_ID,
    concurrency=ExecutorConcurrency("parent_hashes"),
    implementation=execute_document_section_note,
    reconciler=reconcile_document_section_note,
)

EXECUTORS.register(SECTION_NOTE_EXECUTOR)


# --------------------------------------------------------------------------- #
# documents.requirement_mapping (Stage I / Phase 5): the gap assessment, which
# since framework 4d writes each verdict into a requirement register's
# coverage column.
# --------------------------------------------------------------------------- #
@dataclass
class DocumentRequirementMappingExecutorTarget:
    """Mutable target for committing one verdict into one register cell."""

    workspace: Workspace
    run_id: str
    register_id: str
    column_id: str
    item_id: str
    #: What the verdict is judged on (``requirement_registers.assessment_basis``).
    basis: str | None
    target_document_ids: tuple[str, ...]
    candidates_by_id: Mapping[str, Mapping[str, object]]
    model: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.workspace, Workspace):
            raise ValueError("Gap assessment target requires a Workspace.")
        if not str(self.run_id or "").strip():
            raise ValueError("Gap assessment target requires a run_id.")
        if not (self.register_id and self.column_id and self.item_id):
            raise ValueError("Gap assessment target requires a register, column and requirement.")
        if not self.target_document_ids:
            raise ValueError("Gap assessment target requires the documents assessed against.")


def _validated_requirement_mapping(
    request: ExecutorRequest, raw_target: object
) -> tuple[DocumentRequirementMappingExecutorTarget, dict]:
    if not isinstance(raw_target, DocumentRequirementMappingExecutorTarget):
        raise WorkspaceError(
            "Requirement mapping executor requires a DocumentRequirementMappingExecutorTarget."
        )
    expected_refs = {document_ref(tid) for tid in raw_target.target_document_ids}
    if set(request.expected_parents) != expected_refs:
        raise WorkspaceError(
            "Gap assessment executor requires the target documents' parent hashes."
        )
    verdict = str(request.proposal.get("verdict") or "")
    if verdict not in document_requirements.VERDICTS:
        raise WorkspaceError(f"Unsupported requirement mapping verdict '{verdict}'.")
    cited_ids = [
        str(cid).strip()
        for cid in (request.proposal.get("cited_candidate_ids") or [])
        if str(cid or "").strip()
    ]
    target_citations: list[dict] = []
    for cid in cited_ids:
        cand = raw_target.candidates_by_id.get(cid)
        if cand is None:
            raise WorkspaceError(f"Unknown retrieved candidate citation '{cid}'.")
        target_citations.append(_plain_json(cand))
    cov_map: dict[str, dict] = {}
    for entry in request.proposal.get("target_coverage") or []:
        if not isinstance(entry, Mapping):
            continue
        doc_id = str(entry.get("document_id") or "")
        if not doc_id:
            continue
        cov_map[doc_id] = {
            "status": str(entry.get("status") or "not_found"),
            "summary": str(entry.get("summary") or "").strip(),
            "citation_ids": [
                str(cid).strip()
                for cid in (entry.get("cited_candidate_ids") or [])
                if str(cid or "").strip() in raw_target.candidates_by_id
            ],
        }
    gap = "" if verdict == "covered" else str(request.proposal.get("gap") or "").strip()
    cell = {
        "verdict": verdict,
        "note": gap,
        "support": list(dict.fromkeys(
            f"document:{citation['document_id']}"
            for citation in target_citations
            if citation.get("document_id")
        )),
        "detail": {
            "basis": raw_target.basis,
            "rationale": str(request.proposal.get("rationale") or "").strip(),
            "gap": gap,
            "target_citations": target_citations,
            "target_coverage": cov_map,
            "candidates_considered": int(
                request.proposal.get("candidates_considered")
                or len(raw_target.candidates_by_id)
            ),
            "agent_run_id": raw_target.run_id,
            "unit_id": str(request.unit_id or ""),
            "model": raw_target.model,
        },
    }
    return raw_target, cell


def _requirement_mapping_result(
    request: ExecutorRequest,
    workspace: Workspace,
    target: DocumentRequirementMappingExecutorTarget,
    *,
    revision_before: int,
    verdict: str,
    status: str,
    target_citations: int,
) -> ExecutorResult:
    ref = f"requirement_register:{target.register_id}"
    digest = hashlib.sha1(
        f"{target.register_id}:{target.column_id}:{target.item_id}:{verdict}:{status}:"
        f"{target_citations}".encode("utf-8")
    ).hexdigest()
    return ExecutorResult(
        executor_id=request.executor_id,
        capability_id=request.capability_id,
        unit_id=request.unit_id,
        workspace_revision_before=revision_before,
        workspace_revision_after=workspace.revision,
        artifact_refs=[ref],
        applied_parents=dict(request.expected_parents),
        postcondition_hashes={ref: digest},
        output={
            # ``kept``: an auditor answered the cell before the verdict landed.
            "status": status,
            "register_id": target.register_id,
            "column_id": target.column_id,
            "item_id": target.item_id,
            "verdict": verdict,
            "target_citations": target_citations,
        },
    )


def execute_document_requirement_mapping(
    request: ExecutorRequest, raw_target: object
) -> ExecutorResult:
    """Commit one verdict into its register cell, with the revision. A cell
    the auditor answered meanwhile is left as they answered it."""
    target, cell = _validated_requirement_mapping(request, raw_target)
    state: dict[str, object] = {}

    def commit(fresh: Workspace) -> str:
        state["revision_before"] = fresh.revision
        outcome = requirement_registers.record_assessment(
            requirement_registers.get(fresh, target.register_id),
            target.item_id,
            target.column_id,
            verdict=cell["verdict"],
            note=cell["note"],
            support=cell["support"],
            detail=cell["detail"],
        )
        state["status"] = "committed" if outcome == "recorded" else "kept"
        return outcome

    committed = mutate(
        target.workspace,
        commit,
        expected_parents=request.expected_parents,
    )
    target.workspace = committed.workspace
    return _requirement_mapping_result(
        request,
        committed.workspace,
        target,
        revision_before=int(state["revision_before"]),
        verdict=str(cell["verdict"]),
        status=str(state["status"]),
        target_citations=len(cell["detail"]["target_citations"]),
    )


def reconcile_document_requirement_mapping(
    request: ExecutorRequest, raw_target: object
) -> ExecutorReconciliation:
    """Prove whether this verdict was already committed for this run."""
    target, cell = _validated_requirement_mapping(request, raw_target)
    current = Workspace(target.workspace.root)
    record = requirement_registers.find(current, target.register_id)
    item = requirement_registers.find_item(record, target.item_id) if record else None
    stored = dict(((item or {}).get("cells") or {}).get(target.column_id) or {})
    detail = dict(stored.get("detail") or {})
    if (
        str(detail.get("agent_run_id") or "") == target.run_id
        and str(detail.get("unit_id") or "") == str(request.unit_id or "")
    ):
        target.workspace = current
        return ExecutorReconciliation(
            "already_applied",
            result=_requirement_mapping_result(
                request,
                current,
                target,
                revision_before=current.revision,
                verdict=str(stored.get("value") or ""),
                status="committed",
                target_citations=len(detail.get("target_citations") or []),
            ),
            reason="This verdict already landed in the register.",
        )
    return ExecutorReconciliation("not_applied")


REQUIREMENT_MAPPING_EXECUTOR = ExecutorDefinition(
    executor_id=REQUIREMENT_MAPPING_EXECUTOR_ID,
    concurrency=ExecutorConcurrency("parent_hashes"),
    implementation=execute_document_requirement_mapping,
    reconciler=reconcile_document_requirement_mapping,
)

EXECUTORS.register(REQUIREMENT_MAPPING_EXECUTOR)


# --------------------------------------------------------------------------- #
# documents.checklist_scope: one batch of a register's requirements scoped for
# the checklist, committed into the register's review scope column.
# --------------------------------------------------------------------------- #
CHECKLIST_SCOPE_EXECUTOR_ID = "documents.checklist_scope"


@dataclass
class ChecklistScopeExecutorTarget:
    """Mutable target for committing one batch of scope decisions."""

    workspace: Workspace
    run_id: str
    register_id: str
    #: Each requirement this batch decides, in register order, with the basis
    #: it was decided on — the requirement as worded and the instruction.
    bases: Mapping[str, str]
    instruction: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.workspace, Workspace):
            raise ValueError("Checklist scope target requires a Workspace.")
        if not str(self.run_id or "").strip():
            raise ValueError("Checklist scope target requires a run_id.")
        if not self.register_id or not self.bases:
            raise ValueError("Checklist scope target requires a register and its requirements.")


def _validated_checklist_scope(
    request: ExecutorRequest, raw_target: object
) -> tuple[ChecklistScopeExecutorTarget, list[dict]]:
    if not isinstance(raw_target, ChecklistScopeExecutorTarget):
        raise WorkspaceError("Checklist scope executor requires a ChecklistScopeExecutorTarget.")
    if set(request.expected_parents) != {f"requirement_register:{raw_target.register_id}"}:
        raise WorkspaceError("Checklist scope executor requires the register's parent hash.")
    decisions = [
        dict(entry) for entry in request.proposal.get("items") or [] if isinstance(entry, Mapping)
    ]
    decided = {str(entry.get("item_id") or "") for entry in decisions}
    if decided != set(raw_target.bases):
        raise WorkspaceError("A checklist scope batch must decide exactly the requirements it was given.")
    for entry in decisions:
        if entry.get("decision") not in ("include", "exclude"):
            raise WorkspaceError(f"Unsupported checklist decision '{entry.get('decision')}'.")
    return raw_target, decisions


def _checklist_scope_result(
    request: ExecutorRequest,
    workspace: Workspace,
    target: ChecklistScopeExecutorTarget,
    *,
    revision_before: int,
    counts: Mapping[str, int],
) -> ExecutorResult:
    ref = f"requirement_register:{target.register_id}"
    digest = hashlib.sha1(
        (
            f"{target.register_id}:{','.join(target.bases)}:"
            f"{counts.get('per_instance')}:{counts.get('entity_wide')}:{counts.get('kept')}"
        ).encode("utf-8")
    ).hexdigest()
    return ExecutorResult(
        executor_id=request.executor_id,
        capability_id=request.capability_id,
        unit_id=request.unit_id,
        workspace_revision_before=revision_before,
        workspace_revision_after=workspace.revision,
        artifact_refs=[ref],
        applied_parents=dict(request.expected_parents),
        postcondition_hashes={ref: digest},
        output={
            "register_id": target.register_id,
            "per_instance": int(counts.get("per_instance") or 0),
            "entity_wide": int(counts.get("entity_wide") or 0),
            # A person set the cell first, so it stands.
            "kept": int(counts.get("kept") or 0),
        },
    )


def execute_checklist_scope(request: ExecutorRequest, raw_target: object) -> ExecutorResult:
    """Commit one batch's scope decisions into the register's scope column."""
    target, decisions = _validated_checklist_scope(request, raw_target)
    state: dict[str, object] = {}

    def commit(fresh: Workspace) -> dict:
        state["revision_before"] = fresh.revision
        record = requirement_registers.get(fresh, target.register_id)
        requirement_registers.ensure_scope_column(record, target.instruction)
        counts = {"per_instance": 0, "entity_wide": 0, "kept": 0}
        for entry in decisions:
            item_id = str(entry["item_id"])
            outcome = requirement_registers.record_scope(
                record,
                item_id,
                entry,
                basis=target.bases[item_id],
                run_id=target.run_id,
                unit_id=str(request.unit_id or ""),
            )
            if outcome == "kept":
                counts["kept"] += 1
            elif entry.get("decision") == "include":
                counts["per_instance"] += 1
            else:
                counts["entity_wide"] += 1
        record["updated"] = requirement_registers.utcnow()
        state["counts"] = counts
        return counts

    # Guarded on the register: a requirement reworded while the batch was
    # decided fails the batch, and it is owed again. Its scope column is
    # outside the register's material hash, so the batches beside it do not.
    committed = mutate(target.workspace, commit, expected_parents=request.expected_parents)
    target.workspace = committed.workspace
    return _checklist_scope_result(
        request,
        committed.workspace,
        target,
        revision_before=int(state["revision_before"]),
        counts=dict(state["counts"]),
    )


def reconcile_checklist_scope(
    request: ExecutorRequest, raw_target: object
) -> ExecutorReconciliation:
    """Prove whether this batch's decisions already landed for this run."""
    target, _decisions = _validated_checklist_scope(request, raw_target)
    current = Workspace(target.workspace.root)
    record = requirement_registers.find(current, target.register_id)
    column = requirement_registers.scope_column(record) if record else None
    if record is None or column is None:
        return ExecutorReconciliation("not_applied")
    cells = {
        str(item.get("id")): dict(item.get("cells") or {}).get(column["id"]) or {}
        for item in requirement_registers.items(record)
    }
    landed = [cells.get(item_id) or {} for item_id in target.bases]
    if all(
        str((cell.get("detail") or {}).get("agent_run_id") or "") == target.run_id
        and str((cell.get("detail") or {}).get("unit_id") or "") == str(request.unit_id or "")
        for cell in landed
    ):
        target.workspace = current
        return ExecutorReconciliation(
            "already_applied",
            result=_checklist_scope_result(
                request,
                current,
                target,
                revision_before=current.revision,
                counts={
                    "per_instance": sum(cell.get("value") == "per_instance" for cell in landed),
                    "entity_wide": sum(cell.get("value") == "entity_wide" for cell in landed),
                    "kept": 0,
                },
            ),
            reason="This batch's scope already landed in the register.",
        )
    return ExecutorReconciliation("not_applied")


CHECKLIST_SCOPE_EXECUTOR = ExecutorDefinition(
    executor_id=CHECKLIST_SCOPE_EXECUTOR_ID,
    concurrency=ExecutorConcurrency("parent_hashes"),
    implementation=execute_checklist_scope,
    reconciler=reconcile_checklist_scope,
)

EXECUTORS.register(CHECKLIST_SCOPE_EXECUTOR)


SEGMENT_EXECUTOR_ID = "documents.segment"


@dataclass
class DocumentSegmentExecutorTarget:
    """Mutable target for segmenting one multi-page evidence document."""

    workspace: Workspace
    run_id: str
    document_id: str
    extracted: Mapping[str, object] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.workspace, Workspace):
            raise ValueError("Document segment target requires a Workspace.")
        for field_name in ("run_id", "document_id"):
            value = str(getattr(self, field_name) or "").strip()
            if not value:
                raise ValueError(f"Document segment target requires a {field_name}.")
            setattr(self, field_name, value)
        if not isinstance(self.extracted, Mapping) or not self.extracted.get("pages"):
            raise ValueError("Document segment target requires an extraction payload.")


def _segment_result(
    request: ExecutorRequest,
    workspace: Workspace,
    *,
    revision_before: int,
    document_id: str,
    record: Mapping[str, object],
) -> ExecutorResult:
    sub_ids = [str(v) for v in record.get("sub_document_ids") or []]
    refs = [document_ref(document_id), *(document_ref(sid) for sid in sub_ids)]
    return ExecutorResult(
        executor_id=request.executor_id,
        capability_id=request.capability_id,
        unit_id=request.unit_id,
        workspace_revision_before=revision_before,
        workspace_revision_after=workspace.revision,
        artifact_refs=refs,
        applied_parents=dict(request.expected_parents),
        postcondition_hashes=parent_hashes(workspace, refs),
        output={
            "status": "committed",
            "document_id": document_id,
            "method": str(record.get("method") or "deterministic"),
            "segmented": bool(record.get("segmented")),
            "part_count": len(list(record.get("parts") or [])),
            "sub_document_ids": sub_ids,
            "segmentation_identity": str(record.get("segmentation_identity") or ""),
            "superseded_reading_type": str(record.get("superseded_reading_type") or ""),
        },
    )


def execute_document_segment(
    request: ExecutorRequest, raw_target: object
) -> ExecutorResult:
    """Commit one evidence document's segmentation decision and sub-documents."""
    from ... import document_segmentation

    if not isinstance(raw_target, DocumentSegmentExecutorTarget):
        raise WorkspaceError("Unsupported document segment target.")
    target = raw_target
    proposal = request.proposal
    if not isinstance(proposal, Mapping):
        raise WorkspaceError("Document segmentation requires a proposal.")
    parent_ref = document_ref(target.document_id)
    if set(request.expected_parents) != {parent_ref}:
        raise WorkspaceError(
            "Document segment executor requires exactly its document parent hash."
        )
    parts = list(proposal.get("parts") or [])
    method = str(proposal.get("method") or "deterministic")
    reason = str(proposal.get("reason") or "")
    state: dict[str, object] = {}

    def commit(fresh: Workspace) -> dict:
        state["revision_before"] = fresh.revision
        return document_segmentation.apply_segmentation(
            fresh,
            target.document_id,
            target.extracted,
            parts,
            method=method,
            reason=reason,
        )

    committed = mutate(
        target.workspace,
        commit,
        expected_parents=request.expected_parents,
    )
    target.workspace = committed.workspace
    return _segment_result(
        request,
        committed.workspace,
        revision_before=int(state["revision_before"]),
        document_id=target.document_id,
        record=dict(committed.value),
    )


def reconcile_document_segment(
    request: ExecutorRequest, raw_target: object
) -> ExecutorReconciliation:
    from ... import document_segmentation

    if not isinstance(raw_target, DocumentSegmentExecutorTarget):
        raise WorkspaceError("Unsupported document segment target.")
    target = raw_target
    current = Workspace(target.workspace.root)
    if not document_segmentation.is_current(
        current, target.document_id, target.extracted
    ):
        return ExecutorReconciliation("not_applied")
    record = document_segmentation.load_segmentation(current, target.document_id)
    if record is None:
        return ExecutorReconciliation("not_applied")
    target.workspace = current
    return ExecutorReconciliation(
        "already_applied",
        result=_segment_result(
            request,
            current,
            revision_before=current.revision,
            document_id=target.document_id,
            record=record,
        ),
        reason="This document's segmentation already holds.",
    )


SEGMENT_EXECUTOR = ExecutorDefinition(
    executor_id=SEGMENT_EXECUTOR_ID,
    concurrency=ExecutorConcurrency("parent_hashes"),
    implementation=execute_document_segment,
    reconciler=reconcile_document_segment,
)

EXECUTORS.register(SEGMENT_EXECUTOR)


ANALYSIS_EXECUTOR = ExecutorDefinition(
    executor_id=ANALYSIS_EXECUTOR_ID,
    concurrency=ExecutorConcurrency("parent_hashes"),
    implementation=execute_document_analysis,
    reconciler=reconcile_document_analysis,
)

EXECUTORS.register(ANALYSIS_EXECUTOR)


__all__ = [
    "ANALYSIS_EXECUTOR",
    "ANALYSIS_EXECUTOR_ID",
    "SECTION_NOTE_EXECUTOR",
    "SECTION_NOTE_EXECUTOR_ID",
    "DocumentSectionNoteExecutorTarget",
    "SEGMENT_EXECUTOR",
    "SEGMENT_EXECUTOR_ID",
    "DocumentSegmentExecutorTarget",
    "REQUIREMENT_MAPPING_EXECUTOR",
    "REQUIREMENT_MAPPING_EXECUTOR_ID",
    "DocumentRequirementMappingExecutorTarget",
    "CHECKLIST_SCOPE_EXECUTOR",
    "CHECKLIST_SCOPE_EXECUTOR_ID",
    "ChecklistScopeExecutorTarget",
    "TRANSCRIPT_EXECUTOR",
    "TRANSCRIPT_EXECUTOR_ID",
    "DocumentTranscriptExecutorTarget",
    "DOCUMENT_REVIEW_REQUIRED",
    "DOCUMENT_REQUIRES_VISION",
    "DOCUMENT_TEXT_UNAVAILABLE",
    "DOCUMENT_TYPE_PRESERVED",
    "DOCUMENT_VISUAL_SOURCE_UNSUPPORTED",
    "GROUP_MERGE_FAILED",
    "PARTIAL_COVERAGE",
    "VISUAL_PREPARATION_FAILED",
    "DocumentAnalysisExecutorTarget",
    "analysis_ref",
    "document_ref",
    "execute_document_analysis",
    "execute_document_section_note",
    "extract_text",
    "reconcile_document_analysis",
    "reconcile_document_section_note",
]
