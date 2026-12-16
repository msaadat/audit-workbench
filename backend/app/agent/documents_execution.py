"""Document-side composition of the domain-neutral capability scheduler.

Every document capability is bound to a native scheduler path: a per-unit
pipeline binding for the two model-backed capabilities (chunk mapping and
reduction) and a per-unit deterministic computation for extraction and the
auditor-review outcome. This module owns only the document-shaped glue the
scheduler must not know about — which worker and executor a unit uses, the
declared context scope it resolves, the chunk proposals a reduction consumes,
the document status projection, the scope checkpoint, and the completion
projection.

Chunk units are the one capability declared with the parallel barrier: they are
independent, they commit nothing, and their durable outcome is the persisted
proposal the reduction reads. That is what lets the scheduler fan them out under
``max_llm_concurrency``, all-settled, so one failed chunk never discards the
proposals its siblings already paid for.
"""

from __future__ import annotations

from collections.abc import Mapping
import hashlib
import uuid

from .. import (
    document_analysis,
    document_classification,
    document_masters,
    document_media,
    document_outline,
    document_requirements,
    document_schemas,
    document_segmentation,
    document_types,
    intake,
    requirement_registers,
)
from .. import documents as document_service
from ..text import counted
from ..workspace_transactions import parent_hashes
from ..workspaces import AUDIT_PLAN_WORKSPACE_KIND, Workspace, WorkspaceError
from . import narration, store, workflow
from .base import BaseRunner
from .workflow import semantic_unit_id
from .capabilities import DOCUMENTS_REGISTRY
from .capabilities import documents as document_capabilities
from .capabilities.documents import (
    DOCUMENT_SCOPE_CHECKPOINT,
    MAX_SCOPE_DOCUMENTS,
    STAGE_CHECKPOINTS,
    DocumentScope,
    analysis_unit_specs,
    analyzable,
    chunk_specs,
    corpus_scope,
    evidence_read_media,
    evidence_read_page_origins,
    evidence_read_pages,
    evidence_read_supplied_pages,
    evidence_read_text,
    has_generated_analysis,
    has_usable_analysis,
    page_limit,
    requirement_for_unit,
    requirement_mapping_model_turns,
    requirement_mapping_unit_ceiling,
    resolve_requirement_mapping_scope,
    resolve_checklist_scope,
    checklist_batch_for_unit,
    checklist_scope_model_turns,
    section_note_completion_allowance,
    preparation_model_turns,
    read_over_window,
    resolve_document_scope,
    transcribable_pages,
    transcription_plan,
    unsupported_visual_documents,
    visual_page_limit,
)
from .context import (
    GROUP_MERGE_BUDGET_CHARACTERS,
    ContextResolver,
    document_category_scope,
    document_chunk_scope,
    document_classification_scope,
    document_evidence_read_scope,
    document_segmentation_scope,
    document_structured_chunk_scope,
    document_reduction_scope,
    document_requirement_mapping_scope,
    document_visual_page_scope,
    checklist_scope_context,
    plan_document_groups,
)
from .executors import EXECUTORS
from .executors.documents import (
    DocumentCategoryExecutorTarget,
    DocumentClassificationExecutorTarget,
    DocumentReadExecutorTarget,
    DocumentRequirementMappingExecutorTarget,
    DocumentSectionNoteExecutorTarget,
    DocumentSegmentExecutorTarget,
    DocumentStampExecutorTarget,
    DocumentTranscriptExecutorTarget,
    REQUIREMENT_MAPPING_EXECUTOR_ID,
    CHECKLIST_SCOPE_EXECUTOR_ID,
    ChecklistScopeExecutorTarget,
    SECTION_NOTE_EXECUTOR_ID,
    SEGMENT_EXECUTOR_ID,
    TRANSCRIPT_EXECUTOR_ID,
    DOCUMENT_REVIEW_REQUIRED,
    DOCUMENT_REQUIRES_VISION,
    DOCUMENT_TEXT_UNAVAILABLE,
    DOCUMENT_TYPE_PRESERVED,
    DOCUMENT_VISUAL_SOURCE_UNSUPPORTED,
    GROUP_MERGE_FAILED,
    PARTIAL_COVERAGE,
    VISUAL_PREPARATION_FAILED,
    DocumentAnalysisExecutorTarget,
    analysis_ref,
    document_ref,
    extract_text,
)
from .execution_support import (
    refresh_workspace,
    resolve_context,
    stage_checkpoint,
    workflow_scope,
)
from .runtime import (
    BoundUnitPipeline,
    CapabilityExecution,
    CapabilityExecutionRegistry,
    DeterministicUnitResult,
    FinishProjection,
    RunRuntime,
    UnitPipeline,
    UnitPipelineRequest,
    UnitSidecarStore,
    WorkflowRunner,
    first_unit_error,
    fold_terminal_status,
    unsettled_capabilities,
)
from .workers import WORKERS, plan_documents
from .workers.checklist_scope import CHECKLIST_SCOPE_WORKER_ID
from .workers.documents import (
    CATEGORY_WORKER_ID,
    CLASSIFY_WORKER_ID,
    READ_WORKER_ID,
    master_descriptor,
    STRUCTURED_WORKER_ID,
    schema_descriptor,
    CHUNK_WORKER,
    CHUNK_WORKER_ID,
    GROUP_MERGE_WORKER_ID,
    REDUCTION_WORKER_ID,
    REQUIREMENT_MAPPING_WORKER,
    REQUIREMENT_MAPPING_WORKER_ID,
    SEGMENT_WORKER_ID,
    TRANSCRIBE_WORKER_ID,
    VISUAL_WORKER_ID,
    reprefix_section_note,
)

# Text-modality map profiles, by unit kind. A chunk reads exactly what a
# standard chunk reads, so both resolve ``document_chunk_scope`` and differ only
# in which worker consumes it.
_TEXT_MAP_WORKERS = {
    "document_chunk_analysis": CHUNK_WORKER_ID,
    "document_structured_analysis": STRUCTURED_WORKER_ID,
}


class DocumentWorkflowExecution(BaseRunner):
    """Per-unit document execution bindings and projections for the scheduler."""

    stage_titles = {
        "document_text": "Document text",
        "document_transcription": "Document page transcription",
        "document_outline": "Document outline",
        "document_categories": "Document classification",
        "document_segmentation": "Document segmentation",
        "document_types": "Document types",
        "document_masters": "Evidence readings",
        "document_schemas": "Document schemas",
        "document_chunks": "Document chunk analysis",
        "document_groups": "Document group consolidation",
        "document_analysis": "Document analysis",
        "document_review": "Document analysis review",
        "document_requirements": "Gap assessment",
    }

    def __init__(
        self,
        workspace: Workspace,
        run: dict,
        handle,
        *,
        runtime: RunRuntime | None = None,
        state_lock=None,
        context_resolver: ContextResolver | None = None,
    ):
        super().__init__(workspace, run, handle, runtime=runtime, state_lock=state_lock)
        self.context_resolver = context_resolver or ContextResolver()
        self.reading_workers = (
            plan_documents.WORKER_OVERRIDES
            if document_analysis.reading_profile(workspace) == document_analysis.ANNUAL_PLANNING
            else {}
        )
        self.sidecars = UnitSidecarStore(workspace, run["id"])
        self.unit_pipeline: UnitPipeline | None = None
        self.scheduler: WorkflowRunner | None = None
        self._emitted_warnings: set[str] = set()

    # ------------------------------------------------------------- scheduling
    def _refresh_dynamic_limits(self) -> None:
        """Size the model budget from the chunks actually in scope.

        Document analysis is one turn per source chunk plus one reduction per
        document, so the budget follows the resolved scope and the real chunk
        count rather than a fixed constant — plus the classification and schema
        turns the run spends before it reaches any analysis, which are stages of
        this same workflow and were previously unbudgeted.
        """
        scope = workflow_scope(self.run)
        document_scope = self.scope()
        specs = [
            item
            for document_id in document_scope.document_ids
            for item in analysis_unit_specs(self.ws, document_id, scope)
        ]
        text_units = sum(item["kind"] in _TEXT_MAP_WORKERS for item in specs)
        visual_units = sum(
            item["kind"] == "document_visual_page_analysis"
            and not item.get("unsupported_reason")
            for item in specs
        )
        transcription_units = len(
            document_capabilities._pages_transcribed_units(self.ws, scope)
        )
        total_vision_units = visual_units + transcription_units
        preparation = preparation_model_turns(self.ws, scope)
        planned_groups = sum(
            len(groups)
            for groups in (scope.get("document_analysis_groups") or {}).values()
        )
        requested_outcomes = set(
            (self.run.get("workflow") or {}).get("requested_outcomes") or []
        )
        req_turns = (
            requirement_mapping_model_turns(self.ws, scope)
            if "documents.requirements_mapped" in requested_outcomes
            else 0
        )
        req_unit_ceiling = (
            requirement_mapping_unit_ceiling(self.ws, scope)
            if "documents.requirements_mapped" in requested_outcomes
            else 0
        )
        # A batch of twenty requirements is a larger prompt than one gap
        # judgment, so it is counted on its own allowance below.
        checklist_turns = (
            checklist_scope_model_turns(self.ws, scope)
            if "documents.checklist_scoped" in requested_outcomes
            else 0
        )
        calculated = 4 + len(specs) + planned_groups + 2 * max(
            1, len(document_scope.document_ids)
        ) + preparation + req_turns + checklist_turns
        prompt_allowance = (
            4 * 12_000
            + text_units * 12_000
            + total_vision_units * 20_480
            + planned_groups * 15_000
            + max(1, len(document_scope.document_ids)) * 12_000
            + preparation * 12_000
            + req_turns * 8_000
            + checklist_turns * 24_000
        )
        self.update_limits(
            {
                "max_model_turns": calculated,
                "max_estimated_prompt_tokens": prompt_allowance,
                "max_completion_tokens": calculated * 4_000
                + section_note_completion_allowance(text_units),
                "max_units_per_stage": max(
                    250,
                    len(specs),
                    transcription_units,
                    visual_page_limit(scope),
                    req_unit_ceiling,
                ),
                "max_image_parts": max(4, total_vision_units * 4),
                "max_prepared_image_bytes": max(
                    12 * 1024 * 1024,
                    total_vision_units * 12 * 1024 * 1024,
                ),
                "max_prepared_image_pixels": max(
                    12_000_000, total_vision_units * 12_000_000
                ),
            },
            grow_only=True,
        )

    def scope(self) -> DocumentScope:
        return resolve_document_scope(self.ws, workflow_scope(self.run))

    def milestone_projection(
        self,
        subject: Workspace,
        run: dict,
        capability: workflow.Capability,
        stage: dict,
    ) -> dict | None:
        """Project the completed document outcome without exposing document text."""
        self.ws = subject
        requested = set((run.get("workflow") or {}).get("requested_outcomes") or [])
        if capability.id not in {"documents.analysis_generated", "documents.text_ready"}:
            return None
        if (
            capability.id == "documents.text_ready"
            and capability.id not in requested
        ):
            return None
        scope = self.scope()
        if capability.id == "documents.text_ready":
            done = sum(
                unit.get("status") == "succeeded"
                for unit in stage.get("units") or []
            )
            skipped = sum(
                unit.get("status") == "skipped"
                for unit in stage.get("units") or []
            )
            return {
                "headline": "Document content prepared",
                "summary": (
                    f"Prepared extractable content for {done} of "
                    f"{counted(len(scope.document_ids), 'scoped document')}; "
                    f"{skipped} were skipped."
                ),
                "metrics": [
                    {"label": "Documents in scope", "value": len(scope.document_ids)},
                    {"label": "Prepared", "value": done},
                    {"label": "Skipped", "value": skipped},
                ],
            }

        analyzed: list[str] = []
        partial: list[str] = []
        # Observations the analysis recorded against the documents themselves —
        # a policy with no version, minutes that do not say whether they are
        # final. They were once counted on the planning milestone, where they
        # read as defects in the memorandum rather than in the material it was
        # drafted from. They are notes this stage wrote, so they are counted
        # here, against the analyses that hold them.
        noted: list[str] = []
        planning = subject.kind == AUDIT_PLAN_WORKSPACE_KIND
        note_label = "planning implication" if planning else "observation"
        has_reading = has_usable_analysis if planning else has_generated_analysis
        observations = 0
        for document_id in scope.document_ids:
            if not has_reading(subject, document_id):
                continue
            analyzed.append(document_id)
            recorded = len(document_analysis.audit_observations(subject, document_id))
            if recorded:
                noted.append(document_id)
                observations += recorded
            try:
                envelope = document_analysis.load_analysis(subject, document_id)
            except WorkspaceError:
                envelope = {}
            # `load_analysis` returns an envelope — document_id, revisions,
            # generated, effective, candidate, review, status. Coverage lives on
            # the analysis record inside it, never at the top level, so reading
            # `envelope["coverage"]` yields None for every document and reports
            # a fully covered run as entirely partial.
            record = envelope.get("effective") or envelope.get("generated") or {}
            if planning and envelope.get("candidate"):
                record = envelope["candidate"]
            state = str((record.get("coverage") or {}).get("state") or "")
            # Only an explicit non-complete state is partial. An artifact with no
            # coverage block at all is unknown, and "only part of this document
            # was covered" would be a claim its record does not support.
            if state and state != "complete":
                partial.append(document_id)
        skipped = max(0, len(scope.document_ids) - len(analyzed))
        return {
            "status": (
                "completed_with_issues" if partial or skipped else "completed"
            ),
            "headline": "Document analysis complete",
            "summary": (
                f"Generated analyses for {len(analyzed)} of "
                f"{counted(len(scope.document_ids), 'scoped document')}. "
                f"{len(partial)} have partial coverage and {skipped} were not analyzed. "
                + (
                    f"They record {counted(observations, note_label)} across "
                    f"{counted(len(noted), 'document')}. "
                    if observations else ""
                )
                + "Generated analyses remain subject to auditor review."
            ),
            "metrics": [
                {"label": "Documents in scope", "value": len(scope.document_ids)},
                {"label": "Analyses generated", "value": len(analyzed)},
                {"label": "Planning implications" if planning else "Observations recorded", "value": observations},
                {"label": "Partial coverage", "value": len(partial)},
                {"label": "Not analyzed", "value": skipped},
            ],
            "highlights": [
                {
                    "severity": "warning",
                    "label": self._title(document_id),
                    "detail": "Only part of this document was covered.",
                    "artifact_ref": f"document:{document_id}",
                }
                for document_id in partial[:3]
            ],
            "artifact_refs": [
                f"document_analysis:{document_id}" for document_id in analyzed
            ],
        }

    def action(self) -> str:
        """``analyze`` or ``refresh`` — the placement rule for a new artifact.

        ``refresh`` is what an explicit regeneration means at the persistence
        boundary: the new artifact becomes a candidate awaiting the auditor's
        acceptance rather than silently replacing the active one.
        """
        if workflow_scope(self.run).get("generation_mode") == "force":
            return "refresh"
        return str((self.run.get("workflow") or {}).get("document_action") or "analyze")

    def _unreadable_document(
        self, document_id: str, result_refs: tuple[str, ...] = ()
    ) -> DeterministicUnitResult:
        """Settle a document that has no text a model could read.

        A scan with no extractable text is a fact about the file, not a
        judgement call, so in auto mode the run skips it and carries on rather
        than stopping to ask a question with one sensible answer. Permission
        mode still asks, because that is what the mode is for.

        Skipping is never silent: the run warns, narrates the skip, and names
        the document in its closing summary, so a document that contributed
        nothing to the analysis is always visible as such.
        """
        if workflow_scope(self.run).get("permission_mode"):
            return DeterministicUnitResult(
                "awaiting_confirmation", result_refs, DOCUMENT_TEXT_UNAVAILABLE
            )
        title = self._title(document_id)
        narration.note(
            self.run,
            self.emit,
            f"Skipped {title} — no readable text, most likely a scan.",
            kind="skipped",
        )
        return DeterministicUnitResult("skipped", result_refs, DOCUMENT_TEXT_UNAVAILABLE)

    def _preserved_document_type(self, document_id: str) -> DeterministicUnitResult:
        """Settle a document whose type the auditor set themselves.

        Retyping is how an auditor's judgement enters classification, so a run
        that meets one has nothing to decide and nothing to ask: their answer is
        the answer, in permission mode as much as auto. It is a skip rather than
        a success because no work was done, and skips are narrated and named in
        the closing summary — a document the run stepped over is never silent.
        """
        title = self._title(document_id)
        narration.note(
            self.run,
            self.emit,
            f"Left {title} as it is — you set its document type yourself.",
            kind="skipped",
        )
        return DeterministicUnitResult(
            "skipped", (document_ref(document_id),), DOCUMENT_TYPE_PRESERVED
        )

    @staticmethod
    def _parent(unit: dict, prefix: str) -> str:
        return next(
            ref.split(":", 1)[1]
            for ref in unit["parent_refs"]
            if ref.startswith(f"{prefix}:")
        )

    def _title(self, document_id: str) -> str:
        document = next(
            (item for item in self.ws.documents if str(item.get("id")) == document_id),
            None,
        )
        return str((document or {}).get("title") or document_id)

    # ------------------------------------------------------ documents.text_ready
    def _bind_extraction(
        self,
        subject: Workspace,
        run: dict,
        capability: workflow.Capability,
        stage: dict,
        unit: dict,
    ) -> DeterministicUnitResult:
        """Deterministic execution for ``documents.text_ready``.

        Extraction is content-addressed by source hash, so a repeated or resumed
        unit performs no work and produces no second artifact — which is why this
        capability needs no registered executor or receipt. A document with no
        extractable text is not a run failure: it is a document the auditor needs
        to look at, so the unit settles as ``awaiting_confirmation`` with the
        reason durably recorded.
        """
        self.ws = subject
        document_id = self._parent(unit, "document")
        task = self.add_task(
            "document_text", "workflow:document_text", "Document content"
        )
        self.task_status(task, "running")
        extracted = extract_text(
            self.ws,
            document_id,
            force=workflow_scope(self.run).get("generation_mode") == "force",
        )
        if str(extracted.get("state") or "") != "failed":
            # The structured view (page Markdown, regions, headings) is the
            # slow half of extraction, so upload leaves it to this stage.
            extracted = document_service.ensure_structure(self.ws, document_id) or extracted
            if isinstance(extracted.get("structure_error"), dict):
                self._warn_once(
                    f"'{self._title(document_id)}' has no structured layout: "
                    f"{extracted['structure_error'].get('error')}. Its plain text "
                    "is still analysed."
                )
        self.ws = self.ws.reload()
        state = str(extracted.get("state") or "")
        if state == "failed":
            reason = str(
                extracted.get("error") or "The document has no extractable text."
            )
            self.warn(f"'{self._title(document_id)}' cannot be analyzed: {reason}")
            self.task_detail(task, f"{self._title(document_id)}: {reason}")
            self.task_status(task, "completed")
            return self._unreadable_document(document_id, (document_ref(document_id),))
        pages = len(extracted.get("pages") or [])
        self.task_detail(task, f"{self._title(document_id)}: {counted(pages, 'page')} extracted.")
        self.task_status(task, "completed")
        return DeterministicUnitResult("succeeded", (document_ref(document_id),))

    # ------------------------------------------------- documents.outline_ready
    def _bind_outline(
        self,
        subject: Workspace,
        run: dict,
        capability: workflow.Capability,
        stage: dict,
        unit: dict,
    ) -> DeterministicUnitResult:
        """Deterministic execution for ``documents.outline_ready`` (zero model calls)."""
        self.ws = subject
        document_id = self._parent(unit, "document")
        task = self.add_task(
            "document_outline", "workflow:document_outline", "Document outline"
        )
        self.task_status(task, "running")
        outline = document_outline.ensure_outline(
            self.ws,
            document_id,
            force=workflow_scope(self.run).get("generation_mode") == "force",
        )
        self.ws = self.ws.reload()
        if outline is None:
            self.task_detail(
                task, f"{self._title(document_id)}: no extractable content."
            )
            self.task_status(task, "completed")
            return self._unreadable_document(document_id, (document_ref(document_id),))
        headings_count = len(outline.get("headings") or [])
        sections_count = len(outline.get("sections") or [])
        if outline.get("fallback"):
            detail = (
                f"{self._title(document_id)}: "
                f"{counted(sections_count, 'page-group section')} (no headings)."
            )
        else:
            detail = (
                f"{self._title(document_id)}: "
                f"{counted(headings_count, 'heading')}, "
                f"{counted(sections_count, 'section')}."
            )
        self.task_detail(task, detail)
        self.task_status(task, "completed")
        return DeterministicUnitResult("succeeded", (document_ref(document_id),))

    # ------------------------------------------ documents.pages_transcribed
    def _warn_once(self, message: str) -> None:
        if message in self._emitted_warnings:
            return
        self._emitted_warnings.add(message)
        self.warn(message)

    def _warn_transcription_omissions(self) -> None:
        """Surface run-level visual-limit omissions and unsupported non-PDF scans."""
        scope = workflow_scope(self.run)
        doc_scope = corpus_scope(self.ws, scope)
        _allowed, withheld = transcription_plan(self.ws, doc_scope.document_ids, scope)
        if withheld:
            by_doc: dict[str, list[int]] = {}
            for item in withheld:
                by_doc.setdefault(str(item["document_id"]), []).append(int(item["page"]))
            titles = ", ".join(
                f"'{self._title(doc_id)}' ({counted(len(pages), 'page')})"
                for doc_id, pages in by_doc.items()
            )
            limit = visual_page_limit(scope)
            self._warn_once(
                f"{counted(len(withheld), 'page')} in {titles} were not "
                f"transcribed: over the visual page limit ({limit})."
            )
        for item in unsupported_visual_documents(self.ws, doc_scope.document_ids):
            self._warn_once(
                f"'{item['title']}' ({item['suffix']}) contains "
                f"{counted(len(item['pages']), 'image-only page')} that cannot "
                "be transcribed yet (document_visual_source_unsupported)."
            )

    def _warn_uncategorized_textless(self) -> None:
        """Warn when extracted documents still lack any text layer for categorization."""
        scope = workflow_scope(self.run)
        doc_scope = corpus_scope(self.ws, scope)
        classifiable_ids = {
            str(doc.get("id"))
            for doc in document_classification.classifiable(self.ws)
        }
        for document_id in doc_scope.document_ids:
            if document_classification.category(self.ws, document_id):
                continue
            if document_service.cached_extraction(self.ws, document_id) is None:
                continue
            if document_id not in classifiable_ids:
                self._warn_once(
                    f"'{self._title(document_id)}' could not be categorized "
                    "because it has no usable text layer (no_text_layer)."
                )

    def _transcription_spec_for_unit(
        self, document_id: str, unit_id: str
    ) -> dict | None:
        scope = workflow_scope(self.run)
        doc_scope = corpus_scope(self.ws, scope)
        allowed, _withheld = transcription_plan(self.ws, doc_scope.document_ids, scope)
        for spec in allowed:
            if str(spec.get("document_id")) != str(document_id):
                continue
            expected_id = semantic_unit_id(
                "document_page_transcription",
                document_id,
                int(spec["page"]),
                spec["prepared_set_identity"],
            )
            if expected_id == unit_id:
                return spec
        return None

    def _bind_transcription(
        self,
        subject: Workspace,
        run: dict,
        capability: workflow.Capability,
        stage: dict,
        unit: dict,
    ) -> BoundUnitPipeline | DeterministicUnitResult:
        """Bind one scanned PDF page to intake transcription and persist it per page."""
        self.ws = subject
        document_id = self._parent(unit, "document")
        spec = self._transcription_spec_for_unit(document_id, str(unit["id"]))
        if spec is None:
            return DeterministicUnitResult(
                "skipped",
                (),
                "This page no longer requires intake transcription.",
            )
        page_no = int(spec["page"])
        task = self.add_task(
            "document_transcription",
            "workflow:document_transcription",
            "Document page transcription",
        )
        vision = dict((self.run.get("model_profiles") or {}).get("vision") or {})
        if (
            not vision.get("configured")
            or "vision" not in (vision.get("capabilities") or [])
        ):
            if spec.get("visual_layout"):
                self.task_detail(
                    task,
                    f"{self._title(document_id)} page {page_no}: visual-layout page kept as text only (no vision profile configured).",
                )
                self.task_status(task, "completed")
                return DeterministicUnitResult(
                    "skipped",
                    (),
                    "visual_layout_text_only",
                )
            self.task_detail(
                task,
                f"{self._title(document_id)} page {page_no}: a vision profile is required.",
            )
            self.task_status(task, "completed")
            return DeterministicUnitResult(
                "awaiting_confirmation",
                (),
                DOCUMENT_REQUIRES_VISION,
            )
        try:
            handles = document_media.prepare_document_page(
                self.ws, document_id, page_no
            )
        except document_media.MediaPreparationError as error:
            self.warn(
                f"'{self._title(document_id)}' page {page_no} could not be prepared: {error}"
            )
            self.task_detail(task, str(error))
            self.task_status(task, "completed")
            return DeterministicUnitResult(
                "awaiting_confirmation",
                (),
                VISUAL_PREPARATION_FAILED,
            )
        expected = parent_hashes(self.ws, [document_ref(document_id)])
        target = DocumentTranscriptExecutorTarget(
            self.ws,
            self.run["id"],
            document_id,
            page=page_no,
            model=str(vision.get("model") or ""),
            profile_hash=str(vision.get("profile_hash") or ""),
        )

        def context_provider():
            return resolve_context(
                self,
                self.context_resolver,
                capability,
                unit,
                document_visual_page_scope(self.ws, document_id, handles),
            )

        def on_committed(_stage, _unit, outcome) -> DeterministicUnitResult:
            self.ws = target.workspace
            document_analysis.repair_status(self.ws, document_id)
            self.emit(
                "workspace_changed",
                {"kind": "document_transcript", "id": document_id, "page": page_no},
            )
            self.task_detail(
                task,
                f"{self._title(document_id)}: transcribed page {page_no}.",
            )
            self.task_status(task, "completed")
            refs = (
                tuple(outcome.receipt.artifact_refs)
                if outcome.receipt
                else (f"document_transcript:{document_id}:{page_no}",)
            )
            return DeterministicUnitResult("succeeded", refs)

        return BoundUnitPipeline(
            request=UnitPipelineRequest(
                capability_id=capability.id,
                unit_id=unit["id"],
                worker_id=TRANSCRIBE_WORKER_ID,
                executor_id=TRANSCRIPT_EXECUTOR_ID,
                unit_input={
                    "kind": unit.get("kind"),
                    "input_sha1": unit.get("input_sha1"),
                    "parent_refs": list(unit.get("parent_refs") or []),
                    "document_id": document_id,
                    "page": page_no,
                },
                activity={
                    "artifact_refs": list(unit.get("parent_refs") or []),
                    "document_ids": [document_id],
                    "task_id": task["id"],
                    "page_ranges": [page_no],
                },
                expected_revision=self.ws.revision,
                expected_parents=expected,
                capability_definition_hash=workflow.capability_definition_hash(
                    capability
                ),
                approval_kind=None,
                proposal_reference=unit.get("proposal_sidecar"),
                receipt_reference=unit.get("receipt_sidecar"),
                model_profile_hash=str(vision.get("profile_hash") or "") or None,
                input_modalities=("text", "image"),
                prepared_media_hashes=tuple(
                    sorted(str(item["prepared_sha256"]) for item in handles)
                ),
                media_policy_hash=document_media.PREPARATION_POLICY_HASH,
            ),
            context_provider=context_provider,
            context_identity_provider=lambda manifest: self.context_resolver.execution_identity(
                capability, manifest
            ),
            target=target,
            approval_provider=None,
            readiness_provider=None,
            on_committed=on_committed,
        )

    # -------------------------------------- documents.analysis_chunks_ready
    def _document_source_sha1(self, document_id: str) -> str:
        document = next(
            (
                item
                for item in self.ws.documents
                if str(item.get("id")) == str(document_id)
            ),
            None,
        )
        return str((document or {}).get("sha1") or "")

    def _reading_worker_id(self, worker_id: str) -> str:
        worker = self.reading_workers.get(worker_id)
        return worker.worker_id if worker else worker_id

    def _section_note_identity(
        self, chunk: Mapping[str, object]
    ) -> tuple[str, str, str, str, str]:
        """Compute ``(cache_key, worker_hash, prompt_hash, model_profile_hash, model)`` for a text unit."""
        unit_text_sha = str(chunk.get("unit_text_sha") or "")
        text_profile = dict(
            (self.run.get("model_profiles") or {}).get("text") or {}
        )
        model_profile_hash = str(text_profile.get("profile_hash") or "")
        model_name = str(text_profile.get("model") or "")
        worker = self.reading_workers.get(CHUNK_WORKER_ID, CHUNK_WORKER)
        worker_hash = worker.definition_hash
        prompt_hash = worker.prompt_hash
        cache_key = document_analysis.section_note_cache_key(
            unit_text_sha=unit_text_sha,
            worker_id=worker.worker_id,
            worker_hash=worker_hash,
            prompt_hash=prompt_hash,
            model_profile_hash=model_profile_hash,
        )
        return cache_key, worker_hash, prompt_hash, model_profile_hash, model_name

    @staticmethod
    def _relocated_note(
        note: Mapping[str, object], chunk: Mapping[str, object], source_sha1: str
    ) -> dict | None:
        """A note with its citations resolved against ``chunk`` as it stands now.

        A note is keyed by its unit's text, which says nothing about where that
        text sits: the same section repeated in one file, or moved to another
        page in a replacement version, shares one note. Its citations' pages and
        offsets are therefore re-derived here from their excerpts. ``None`` when
        any citation no longer resolves, so the unit is mapped again rather than
        carrying a citation that points nowhere.
        """
        citations = [
            dict(item) for item in note.get("citations") or [] if isinstance(item, Mapping)
        ]
        resolved = document_analysis.validate_citations(
            citations, [dict(chunk)], source_sha1
        )
        if len(resolved) != len(citations):
            return None
        by_id = {str(item.get("id") or ""): item for item in resolved}
        relocated = []
        for item in citations:
            fresh = by_id.get(str(item.get("id") or ""))
            if fresh is None:
                return None
            relocated.append({**item, **fresh})
        relocated_note: dict[str, object] = {
            **dict(note),
            "citations": relocated,
            "pages": [int(page) for page in chunk.get("pages") or [chunk.get("page")]],
        }
        chunk_heading_path = [
            str(part).strip()
            for part in chunk.get("heading_path") or []
            if str(part or "").strip()
        ]
        # Always the unit as it stands now, empty included: a unit that now
        # packs sibling sections has no shared path, and keeping the note's
        # older, narrower one would misplace it in the merge grouping.
        relocated_note["heading_path"] = chunk_heading_path
        chunk_section_ids = [
            str(sid).strip()
            for sid in chunk.get("section_ids") or []
            if str(sid or "").strip()
        ]
        relocated_note["section_ids"] = chunk_section_ids
        chunk_section_titles = [
            str(title).strip()
            for title in chunk.get("section_titles") or []
            if str(title or "").strip()
        ]
        relocated_note["section_titles"] = chunk_section_titles
        return relocated_note

    def _prune_section_notes(
        self, document_id: str, chunks: list[dict], scope: Mapping[str, object]
    ) -> None:
        """Drop the notes of units this document no longer has.

        Notes are kept across a replacement so unchanged units are not mapped
        again; the ones whose text changed are removed here, once an analysis
        over the whole document has committed. A run whose units were narrowed
        (a page limit, or full visual coverage replacing transcripts) has not
        seen the whole document and prunes nothing.
        """
        if page_limit(dict(scope)) or document_id in {
            str(value) for value in scope.get("full_visual_document_ids") or []
        }:
            return
        keep = {
            str(chunk.get("unit_text_sha") or "")
            for chunk in chunks
            if str(chunk.get("unit_text_sha") or "")
        }
        document_analysis.prune_section_notes(
            self.ws, document_id, keep_unit_shas=keep
        )

    def _bind_chunk(
        self,
        subject: Workspace,
        run: dict,
        capability: workflow.Capability,
        stage: dict,
        unit: dict,
    ) -> BoundUnitPipeline | DeterministicUnitResult:
        """Bind one source unit to the shared pipeline.

        Standard text section units persist durable typed notes to
        ``Documents/.analysis/<id>/sections/<unit_text_sha>.json`` through
        ``documents.section_note`` and reuse matching notes across runs with
        zero model calls. Visual-page and legacy structured map units remain
        proposal-only.
        """
        self.ws = subject
        document_id = self._parent(unit, "document")
        chunk = self._map_for_unit(document_id, str(unit["id"]))
        if chunk is None:
            # The extraction this unit was expanded against no longer produces
            # this chunk (a re-extraction, or a narrowed page bound). Skipping is
            # correct: there is no source text left for it to be grounded in.
            return DeterministicUnitResult(
                "skipped",
                (),
                "This source chunk is no longer part of the extracted document.",
            )
        chunk_id = str(chunk["id"])
        task = self.add_task(
            "document_chunks", "workflow:document_chunks", "Document chunk analysis"
        )
        visual = chunk["kind"] == "document_visual_page_analysis"
        structured = chunk["kind"] == "document_structured_analysis"
        chunk_pages = [int(p) for p in (chunk.get("pages") or [chunk["page"]])]
        page_label = (
            f"pages {chunk_pages[0]}–{chunk_pages[-1]}"
            if len(chunk_pages) > 1
            else f"page {chunk_pages[0]}"
        )
        unit_text_sha = str(chunk.get("unit_text_sha") or "")
        note_target: DocumentSectionNoteExecutorTarget | None = None
        note_expected_parents: dict[str, str] = {}
        if not visual and not structured and unit_text_sha:
            scope = workflow_scope(self.run)
            source_sha1 = self._document_source_sha1(document_id)
            (
                cache_key,
                worker_hash,
                prompt_hash,
                model_profile_hash,
                model_name,
            ) = self._section_note_identity(chunk)
            if not scope.get("force_section_notes") and source_sha1:
                # Content-addressed: a note made for the same unit text under the
                # same worker and model is this unit's note, whichever version of
                # the file it was written against. It is reused only if every
                # citation it holds resolves in this unit as it stands now.
                cached_note = document_analysis.load_section_note(
                    self.ws,
                    document_id,
                    unit_text_sha,
                    cache_key=cache_key,
                )
                if cached_note is not None and self._relocated_note(
                    cached_note, chunk, source_sha1
                ) is not None:
                    self.task_detail(
                        task,
                        f"{self._title(document_id)}: reused section note for {page_label}.",
                    )
                    self.task_status(task, "completed")
                    return DeterministicUnitResult(
                        "succeeded",
                        (f"document_section_note:{document_id}:{unit_text_sha[:12]}",),
                    )
            if source_sha1:
                note_target = DocumentSectionNoteExecutorTarget(
                    workspace=self.ws,
                    run_id=self.run["id"],
                    document_id=document_id,
                    unit_text_sha=unit_text_sha,
                    chunk_id=chunk_id,
                    cache_key=cache_key,
                    source_sha1=source_sha1,
                    worker_id=self._reading_worker_id(CHUNK_WORKER_ID),
                    worker_hash=worker_hash,
                    prompt_hash=prompt_hash,
                    model_profile_hash=model_profile_hash,
                    model=model_name,
                )
                note_expected_parents = parent_hashes(
                    self.ws, [document_ref(document_id)]
                )
        structured_input: dict = {}
        if structured:
            document_type = document_classification.document_type(self.ws, document_id)
            schema = document_schemas.load_schema(self.ws, document_type)
            if schema is None:
                # The schema was re-derived away between expansion and binding.
                # Settling rather than falling back to another profile keeps the
                # extraction honest about what it was going to extract against.
                return DeterministicUnitResult(
                    "awaiting_confirmation",
                    (),
                    f"No schema is current for '{document_type}'.",
                )
            chunks = list(
                analysis_unit_specs(self.ws, document_id, workflow_scope(self.run))
            )
            structured_input = {
                "document_type": document_type,
                # Induction read this document's fields, and this chunk is the
                # whole document. Both together are what make an empty
                # extraction a contradiction rather than a quiet page — see
                # ``validate_structured_proposal``.
                "schema_sampled_this_document": document_id
                in list(schema.get("derived_from") or []),
                "sole_chunk": len(chunks) == 1,
                "schema_fields": list(schema.get("fields") or []),
                "schema_descriptor": schema_descriptor(
                    document_type, schema.get("fields") or []
                ),
                # Stamped onto the extraction so a schema that moves afterwards
                # makes this analysis stale rather than silently reinterpreted.
                "schema_ref": {
                    "document_type": schema["document_type"],
                    "schema_version": schema["schema_version"],
                    "schema_hash": schema["schema_hash"],
                },
            }
        handles: list[dict] = []
        if visual:
            unsupported_reason = str(chunk.get("unsupported_reason") or "")
            if unsupported_reason:
                self.task_detail(
                    task,
                    f"{self._title(document_id)}: visual source is unsupported.",
                )
                self.task_status(task, "completed")
                return DeterministicUnitResult(
                    "awaiting_confirmation",
                    (),
                    DOCUMENT_VISUAL_SOURCE_UNSUPPORTED,
                )
            vision = dict(
                (self.run.get("model_profiles") or {}).get("vision") or {}
            )
            if (
                not vision.get("configured")
                or "vision" not in (vision.get("capabilities") or [])
            ):
                self.task_detail(
                    task,
                    f"{self._title(document_id)}: a vision profile is required.",
                )
                self.task_status(task, "completed")
                return DeterministicUnitResult(
                    "awaiting_confirmation",
                    (),
                    DOCUMENT_REQUIRES_VISION,
                )
            try:
                handles = document_media.prepare_document_page(
                    self.ws, document_id, int(chunk["page"])
                )
            except document_media.MediaPreparationError as error:
                self.warn(
                    f"'{self._title(document_id)}' page {chunk['page']} could "
                    f"not be prepared: {error}"
                )
                self.task_detail(task, str(error))
                self.task_status(task, "completed")
                return DeterministicUnitResult(
                    "awaiting_confirmation",
                    (),
                    VISUAL_PREPARATION_FAILED,
                )

        def context_provider():
            return resolve_context(
                self,
                self.context_resolver,
                capability,
                unit,
                (
                    document_visual_page_scope(
                        self.ws, document_id, handles
                    )
                    if visual
                    else document_structured_chunk_scope(self.ws, document_id, chunk)
                    if structured
                    else document_chunk_scope(self.ws, document_id, chunk)
                ),
            )

        def on_committed(_stage, _unit, outcome) -> DeterministicUnitResult:
            if note_target is not None:
                self.ws = note_target.workspace
                document_analysis.repair_status(self.ws, document_id)
                warning = str(
                    (
                        (getattr(outcome, "proposal", None) or {}).get("soft_size_warning")
                        if outcome is not None
                        else ""
                    )
                    or ""
                ).strip()
                if not warning:
                    stored_note = document_analysis.load_section_note(
                        self.ws,
                        document_id,
                        unit_text_sha,
                        cache_key=note_target.cache_key,
                    )
                    warning = str((stored_note or {}).get("soft_size_warning") or "").strip()
                if warning:
                    self._warn_once(
                        f"'{self._title(document_id)}' ({page_label}): {warning}"
                    )
            self.task_detail(
                task,
                f"{self._title(document_id)}: analyzed {page_label}.",
            )
            self.task_status(task, "completed")
            return DeterministicUnitResult(
                "succeeded",
                (
                    (
                        f"document_visual_page:{document_id}:{chunk['page']}"
                        if visual
                        else f"document_section_note:{document_id}:{unit_text_sha[:12]}"
                        if note_target is not None
                        else f"document_chunk:{document_id}:{chunk_id}"
                    ),
                ),
            )

        return BoundUnitPipeline(
            request=UnitPipelineRequest(
                capability_id=capability.id,
                unit_id=unit["id"],
                worker_id=self._reading_worker_id(
                    VISUAL_WORKER_ID
                    if visual
                    else _TEXT_MAP_WORKERS[str(chunk["kind"])]
                ),
                executor_id=(
                    SECTION_NOTE_EXECUTOR_ID if note_target is not None else None
                ),
                unit_input={
                    "kind": unit.get("kind"),
                    "input_sha1": unit.get("input_sha1"),
                    "parent_refs": list(unit.get("parent_refs") or []),
                    "chunk_id": chunk_id,
                    "unit_text_sha": unit_text_sha,
                    "page": int(chunk["page"]),
                    "pages": chunk_pages,
                    "modality": "image" if visual else "text",
                    "document_id": document_id,
                    **structured_input,
                },
                activity={
                    "artifact_refs": list(unit.get("parent_refs") or []),
                    "document_ids": [document_id],
                    "task_id": task["id"],
                    "page_ranges": chunk_pages,
                },
                expected_revision=self.ws.revision,
                expected_parents=note_expected_parents,
                capability_definition_hash=workflow.capability_definition_hash(capability),
                # A section note is intermediate durable analysis state, never an
                # artifact an auditor approves individually; the reduced analysis
                # is what the auditor reviews.
                approval_kind=None,
                proposal_reference=unit.get("proposal_sidecar"),
                receipt_reference=(
                    unit.get("receipt_sidecar") if note_target is not None else None
                ),
                model_profile_hash=(
                    str(
                        (
                            (self.run.get("model_profiles") or {})
                            .get("vision" if visual else "text", {})
                            .get("profile_hash")
                            or ""
                        )
                    )
                    or None
                ),
                input_modalities=(
                    ("text", "image") if visual else ("text",)
                ),
                prepared_media_hashes=tuple(
                    sorted(
                        str(item["prepared_sha256"]) for item in handles
                    )
                ),
                media_policy_hash=(
                    document_media.PREPARATION_POLICY_HASH
                    if visual
                    else None
                ),
            ),
            context_provider=context_provider,
            context_identity_provider=lambda manifest: self.context_resolver.execution_identity(
                capability, manifest
            ),
            target=note_target,
            approval_provider=None,
            readiness_provider=None,
            on_committed=on_committed,
        )

    def _chunk_unit_id(self, document_id: str, chunk_id: str) -> str:
        return semantic_unit_id("document_chunk", document_id, chunk_id)

    def _map_unit_id(self, document_id: str, spec: dict) -> str:
        if spec["kind"] in _TEXT_MAP_WORKERS:
            return self._chunk_unit_id(
                document_id, str(spec.get("unit_key") or spec["id"])
            )
        return semantic_unit_id(
            "document_visual_page",
            document_id,
            spec["page"],
            spec["prepared_set_identity"],
        )

    def _map_for_unit(self, document_id: str, unit_id: str) -> dict | None:
        """The chunk a semantic unit ID names, resolved forwards.

        Unit IDs are slugified, so they are matched by regenerating each current
        chunk's ID rather than by parsing the unit ID back apart.
        """
        for chunk in analysis_unit_specs(
            self.ws, document_id, workflow_scope(self.run)
        ):
            if self._map_unit_id(document_id, chunk) == unit_id:
                return chunk
        return None

    # ------------------------------------- documents.analysis_generated
    def _bind_category(
        self,
        subject: Workspace,
        run: dict,
        capability,
        stage: dict,
        unit: dict,
    ) -> BoundUnitPipeline | DeterministicUnitResult:
        """Bind one document's category to the shared pipeline.

        Nothing per-workspace travels on this unit beyond the page itself: the
        four values are the same in every engagement, so unlike the type there is
        no catalog to keep in step between the prompt and the validator.
        """
        self.ws = subject
        document_id = self._parent(unit, "document")
        extracted = analyzable(self.ws, document_id)
        if extracted is None:
            return self._unreadable_document(document_id)
        unit_input = dict(unit.get("input_payload") or {})
        text = str(unit_input.get("text") or "") or document_classification.classification_text(
            self.ws, document_id
        )
        if not text:
            return DeterministicUnitResult(
                "awaiting_confirmation",
                (),
                "This document has no extracted text to classify it from.",
            )
        task = self.add_task(
            "document_categories",
            "workflow:document_categories",
            "Document classification",
        )
        target = DocumentCategoryExecutorTarget(self.ws, self.run["id"], document_id)
        expected = parent_hashes(self.ws, [document_ref(document_id)])

        request = UnitPipelineRequest(
            capability_id=capability.id,
            unit_id=unit["id"],
            worker_id=CATEGORY_WORKER_ID,
            executor_id="documents.category",
            unit_input={
                "kind": unit.get("kind"),
                "input_sha1": unit.get("input_sha1"),
                "parent_refs": list(unit.get("parent_refs") or []),
                "document_id": document_id,
                "title": str(unit_input.get("title") or ""),
                "text": text,
            },
            activity={
                "artifact_refs": list(unit.get("parent_refs") or []),
                "document_ids": [document_id],
                "task_id": task["id"],
                "page_ranges": [1],
            },
            expected_revision=self.ws.revision,
            expected_parents=expected,
            capability_definition_hash=workflow.capability_definition_hash(capability),
            # What an engagement holds a document as is a statement, not evidence
            # an auditor signs off. It is revisable — by the same auditor
            # override the type carries — which is where their judgement enters.
            approval_kind=None,
            proposal_reference=unit.get("proposal_sidecar"),
            receipt_reference=unit.get("receipt_sidecar"),
        )

        def context_provider():
            return resolve_context(
                self,
                self.context_resolver,
                capability,
                unit,
                document_category_scope(self.ws, document_id, text),
            )

        def on_committed(_stage, _unit, outcome) -> DeterministicUnitResult:
            self.ws = target.workspace
            refs = (
                tuple(outcome.receipt.artifact_refs)
                if outcome.receipt
                else (document_ref(document_id),)
            )
            self.task_detail(task, f"{self._title(document_id)}: classified.")
            self.task_status(task, "completed")
            return DeterministicUnitResult("succeeded", refs)

        return BoundUnitPipeline(
            request=request,
            target=target,
            context_provider=context_provider,
            context_identity_provider=lambda manifest: self.context_resolver.execution_identity(
                capability, manifest
            ),
            on_committed=on_committed,
        )

    # ------------------------------------------------- documents.segmented
    def _bind_segment(
        self,
        subject: Workspace,
        run: dict,
        capability: workflow.Capability,
        stage: dict,
        unit: dict,
    ) -> BoundUnitPipeline | DeterministicUnitResult:
        """Segment a multi-page evidence pack deterministically, falling back to one bounded model call."""
        self.ws = subject
        document_id = self._parent(unit, "document")
        extracted = document_service.cached_extraction(self.ws, document_id)
        if extracted is None or str(extracted.get("state") or "") == "failed":
            return self._unreadable_document(document_id, (document_ref(document_id),))
        task = self.add_task(
            "document_segmentation",
            "workflow:document_segmentation",
            "Document segmentation",
        )
        self.task_status(task, "running")

        bookmarks: list[dict] = []
        if str(extracted.get("source_suffix") or "").lower() == ".pdf":
            doc = next(
                (item for item in self.ws.documents if str(item.get("id")) == document_id),
                None,
            )
            if doc is not None:
                try:
                    pdf_path = document_service.document_path(self.ws, doc)
                except Exception:
                    pdf_path = None
                if pdf_path is not None and pdf_path.exists():
                    bookmarks = document_outline.extract_pdf_bookmarks(pdf_path)

        detection = document_segmentation.detect_boundaries(
            extracted, bookmarks=bookmarks
        )
        target = DocumentSegmentExecutorTarget(
            self.ws,
            self.run["id"],
            document_id,
            extracted=extracted,
        )
        expected = parent_hashes(self.ws, [document_ref(document_id)])
        base_input = {
            "kind": unit.get("kind"),
            "input_sha1": unit.get("input_sha1"),
            "parent_refs": list(unit.get("parent_refs") or []),
            "document_id": document_id,
            "title": self._title(document_id),
            "page_count": len(extracted.get("pages") or []),
        }

        if not detection["needs_model"]:
            if self.unit_pipeline is None:
                raise WorkspaceError(
                    "The document composition requires a UnitPipeline to commit."
                )
            request = UnitPipelineRequest(
                capability_id=capability.id,
                unit_id=unit["id"],
                worker_id=None,
                executor_id=SEGMENT_EXECUTOR_ID,
                unit_input=base_input,
                activity={
                    "artifact_refs": list(unit.get("parent_refs") or []),
                    "document_ids": [document_id],
                    "task_id": task["id"],
                },
                expected_revision=self.ws.revision,
                expected_parents=expected,
                capability_definition_hash=workflow.capability_definition_hash(capability),
                approval_kind=None,
                proposal_reference=unit.get("proposal_sidecar"),
                receipt_reference=unit.get("receipt_sidecar"),
            )

            def _record(field_name: str):
                def _persist(reference) -> None:
                    unit[field_name] = dict(reference)
                    self.save()

                return _persist

            outcome = self.unit_pipeline.commit_local(
                request,
                proposal={
                    "document_id": document_id,
                    "parts": list(detection["parts"]),
                    "method": str(detection.get("method") or "deterministic"),
                    "reason": str(detection.get("reason") or ""),
                },
                target=target,
                origin="deterministic_segmentation",
                on_proposal_persisted=_record("proposal_sidecar"),
                on_receipt_persisted=_record("receipt_sidecar"),
            )
            self.ws = target.workspace
            return self._segment_settled(task, document_id, outcome, "")

        openings = document_segmentation.page_openings_for_model(extracted)
        request = UnitPipelineRequest(
            capability_id=capability.id,
            unit_id=unit["id"],
            worker_id=SEGMENT_WORKER_ID,
            executor_id=SEGMENT_EXECUTOR_ID,
            unit_input={**base_input, "openings": openings},
            activity={
                "artifact_refs": list(unit.get("parent_refs") or []),
                "document_ids": [document_id],
                "task_id": task["id"],
            },
            expected_revision=self.ws.revision,
            expected_parents=expected,
            capability_definition_hash=workflow.capability_definition_hash(capability),
            approval_kind=None,
            proposal_reference=unit.get("proposal_sidecar"),
            receipt_reference=unit.get("receipt_sidecar"),
        )

        def context_provider():
            return resolve_context(
                self,
                self.context_resolver,
                capability,
                unit,
                document_segmentation_scope(self.ws, document_id, openings),
            )

        def on_committed(_stage, _unit, outcome) -> DeterministicUnitResult:
            self.ws = target.workspace
            return self._segment_settled(
                task, document_id, outcome, " (model fallback)"
            )

        return BoundUnitPipeline(
            request=request,
            context_provider=context_provider,
            context_identity_provider=lambda manifest: self.context_resolver.execution_identity(
                capability, manifest
            ),
            target=target,
            on_committed=on_committed,
        )

    def _segment_settled(
        self, task: dict, document_id: str, outcome, method_note: str
    ) -> DeterministicUnitResult:
        """Report one committed segmentation, and the reading it left stale."""
        receipt = getattr(outcome, "receipt", None)
        output = dict(getattr(receipt, "output", None) or {}) if receipt else {}
        sub_ids = [str(v) for v in output.get("sub_document_ids") or []]
        refs = (
            tuple(receipt.artifact_refs)
            if receipt and getattr(receipt, "artifact_refs", None)
            else (document_ref(document_id),)
        )
        title = self._title(document_id)
        detail = (
            f"{title}: split into {counted(len(sub_ids), 'voucher')}{method_note}."
            if len(sub_ids) >= 2
            else f"{title}: single voucher{method_note or ' (no split)'}."
        )
        superseded = str(output.get("superseded_reading_type") or "")
        if superseded:
            message = (
                f"'{title}' was read as one {superseded} before it was split, and "
                f"that reading still shapes the {superseded} vocabulary. Revise "
                f"that type's vocabulary to rebuild it without the pack."
            )
            self.warn(message)
            detail = f"{detail} {message}"
        self.task_detail(task, detail)
        self.task_status(task, "completed")
        return DeterministicUnitResult("succeeded", refs)

    def _bind_classification(
        self,
        subject: Workspace,
        run: dict,
        capability: workflow.Capability,
        stage: dict,
        unit: dict,
    ) -> BoundUnitPipeline | DeterministicUnitResult:
        """Bind one document's type classification to the shared pipeline.

        The offered catalog and selectable ids come from the unit's expansion
        rather than being recomputed here, because they are what the prompt will
        show and what the semantic validator checks against. Recomputing them at
        bind time would let an auditor coining a type mid-run put the two out of
        step, and a correct answer would then be rejected.
        """
        self.ws = subject
        document_id = self._parent(unit, "document")
        if document_classification.is_auditor_assigned(self.ws, document_id):
            # Expansion excludes these, so reaching one means the auditor typed
            # the document after this run's units were named. Settling here
            # rather than at the commit saves the model turn that could only
            # produce an answer the executor is bound to refuse.
            return self._preserved_document_type(document_id)
        extracted = analyzable(self.ws, document_id)
        if extracted is None:
            return self._unreadable_document(document_id)
        unit_input = dict(unit.get("input_payload") or {})
        text = str(unit_input.get("text") or "") or document_classification.classification_text(
            self.ws, document_id
        )
        if not text:
            return DeterministicUnitResult(
                "awaiting_confirmation",
                (),
                "This document has no extracted text to identify it from.",
            )
        selectable = list(unit_input.get("selectable_types") or [])
        catalog = str(unit_input.get("catalog") or "")
        if not selectable or not catalog:
            local = document_schemas.local_types(self.ws)
            selectable = list(document_schemas.effective_type_ids(self.ws))
            catalog = document_types.prompt_catalog(local_types=local)
        task = self.add_task(
            "document_types", "workflow:document_types", "Document type"
        )
        target = DocumentClassificationExecutorTarget(
            self.ws,
            self.run["id"],
            document_id,
            catalog_sha1=str(
                unit_input.get("catalog_sha1")
                or document_classification.catalog_signature(self.ws)
            ),
        )
        expected = parent_hashes(self.ws, [document_ref(document_id)])

        request = UnitPipelineRequest(
            capability_id=capability.id,
            unit_id=unit["id"],
            worker_id=CLASSIFY_WORKER_ID,
            executor_id="documents.classification",
            unit_input={
                "kind": unit.get("kind"),
                "input_sha1": unit.get("input_sha1"),
                "parent_refs": list(unit.get("parent_refs") or []),
                "document_id": document_id,
                "title": str(unit_input.get("title") or ""),
                "text": text,
                "selectable_types": selectable,
                "catalog": catalog,
                "catalog_sha1": str(
                    unit_input.get("catalog_sha1")
                    or document_classification.catalog_signature(self.ws)
                ),
            },
            activity={
                "artifact_refs": list(unit.get("parent_refs") or []),
                "document_ids": [document_id],
                "task_id": task["id"],
                "page_ranges": [1],
            },
            expected_revision=self.ws.revision,
            expected_parents=expected,
            capability_definition_hash=workflow.capability_definition_hash(capability),
            # A type is a statement about what a document is, not evidence an
            # auditor signs off. It is revisable by retyping, which is where the
            # auditor's judgement enters.
            approval_kind=None,
            proposal_reference=unit.get("proposal_sidecar"),
            receipt_reference=unit.get("receipt_sidecar"),
        )

        def context_provider():
            return resolve_context(
                self,
                self.context_resolver,
                capability,
                unit,
                document_classification_scope(self.ws, document_id, text),
            )

        def conflict_handler(_stage, _unit, error) -> tuple[str, str] | None:
            # The auditor retyped between this bind and the commit. Not a
            # conflict for them to resolve — their answer is already stored —
            # so it settles as the same skip the bind-time check produces.
            if str(error) != DOCUMENT_TYPE_PRESERVED:
                return None
            self._preserved_document_type(document_id)
            return ("skipped", DOCUMENT_TYPE_PRESERVED)

        def on_committed(_stage, _unit, outcome) -> DeterministicUnitResult:
            self.ws = target.workspace
            refs = (
                tuple(outcome.receipt.artifact_refs)
                if outcome.receipt
                else (document_ref(document_id),)
            )
            self.task_detail(task, f"{self._title(document_id)}: typed.")
            self.task_status(task, "completed")
            return DeterministicUnitResult("succeeded", refs)

        return BoundUnitPipeline(
            request=request,
            target=target,
            context_provider=context_provider,
            context_identity_provider=lambda manifest: self.context_resolver.execution_identity(
                capability, manifest
            ),
            conflict_handler=conflict_handler,
            on_committed=on_committed,
        )

    def _bind_evidence_read(
        self,
        subject: Workspace,
        run: dict,
        capability: workflow.Capability,
        stage: dict,
        unit: dict,
    ) -> BoundUnitPipeline | DeterministicUnitResult:
        """Bind one evidence document to be read whole against its type's master.

        Every document binding against state its predecessor committed *is* the
        master accumulating. That is what the sequential barrier buys and why it
        is the mechanism rather than a concession: the parallel path binds every
        unit before running any of them, so a unit's input is resolved at stage
        start and can never see what a sibling settled. Reading the master here,
        at bind time, is the whole design in one line.
        """

        self.ws = subject
        unit_input = dict(unit.get("input_payload") or {})
        document_id = self._parent(unit, "document")
        document_type = str(
            unit_input.get("document_type") or ""
        ) or document_classification.document_type(self.ws, document_id)
        # A PDF or DOCX extracted before the structured/layout view existed
        # upgrades lazily in place without changing extracted_text_sha1.
        document_service.ensure_structure(self.ws, document_id)
        extracted = analyzable(self.ws, document_id)
        if extracted is None:
            return self._unreadable_document(document_id)
        scope = workflow_scope(self.run)
        over = read_over_window(self.ws, document_id, scope)
        if over is not None:
            # Reported, never truncated. A citation binds to text the worker saw,
            # and the master's whole value rests on absence meaning "the document
            # does not state this" rather than "nobody looked at that page".
            return DeterministicUnitResult("awaiting_confirmation", (), over)
        text = evidence_read_text(self.ws, document_id)
        if not text:
            return DeterministicUnitResult(
                "awaiting_confirmation",
                (),
                "This document has no extracted text to read.",
            )
        self._reset_master_once(document_type, scope)
        master = document_masters.master(self.ws, document_type)
        media = evidence_read_media(self.ws, document_id, scope)
        handles, unsupported = self._prepared_read_media(document_id, media)
        if unsupported:
            return DeterministicUnitResult("awaiting_confirmation", (), unsupported)
        vision = dict((self.run.get("model_profiles") or {}).get("vision") or {})
        if handles and (
            not vision.get("configured")
            or "vision" not in (vision.get("capabilities") or [])
        ):
            handles = []
        task = self.add_task(
            "document_analysis", "workflow:document_analysis", "Document analysis"
        )
        mode = document_capabilities.vocabulary_mode(scope)
        supplied_pages = evidence_read_supplied_pages(
            self.ws, document_id, media if handles else ()
        )
        target = DocumentReadExecutorTarget(
            self.ws,
            self.run["id"],
            document_id,
            document_type,
            extracted=extracted,
            action=(
                "refresh"
                if str(scope.get("generation_mode") or "") == "force"
                else "analyze"
            ),
            vocabulary_mode=mode,
            page_origins=evidence_read_page_origins(self.ws, document_id),
            supplied_pages=supplied_pages,
        )
        request = UnitPipelineRequest(
            capability_id=capability.id,
            unit_id=unit["id"],
            worker_id=READ_WORKER_ID,
            executor_id="documents.read",
            unit_input={
                "kind": unit.get("kind"),
                "input_sha1": unit.get("input_sha1"),
                "parent_refs": list(unit.get("parent_refs") or []),
                "document_id": document_id,
                "document_type": document_type,
                "title": str(unit_input.get("title") or ""),
                # Prior art: what this type's documents before it settled on.
                # It travels on the unit input rather than in the prompt, so the
                # prompt hash stays stable while the vocabulary varies per
                # workspace — and a master that moved re-expands this unit rather
                # than leaving a reading made under names nobody else used.
                "master_ref": str(master.get("master_ref") or ""),
                "master_fields": list(master.get("fields") or []),
                "master_descriptor": master_descriptor(
                    document_type,
                    list(master.get("fields") or []),
                    documents_read=len(list(master.get("documents_read") or [])),
                ),
                "vocabulary_mode": mode,
                # Re-preparing a page moves this and the document is read again,
                # rather than being reduced under images it never saw. Same
                # interlock the page-at-a-time path keeps.
                "prepared_set_identities": [
                    str(item.get("prepared_set_identity") or "") for item in media
                ],
            },
            activity={
                "artifact_refs": list(unit.get("parent_refs") or []),
                "document_ids": [document_id],
                "task_id": task["id"],
            },
            expected_revision=self.ws.revision,
            expected_parents=parent_hashes(self.ws, [document_ref(document_id)]),
            capability_definition_hash=workflow.capability_definition_hash(capability),
            approval_kind=None,
            proposal_reference=unit.get("proposal_sidecar"),
            receipt_reference=unit.get("receipt_sidecar"),
        )

        def context_provider():
            return resolve_context(
                self,
                self.context_resolver,
                capability,
                unit,
                document_evidence_read_scope(
                    self.ws,
                    document_id,
                    text,
                    evidence_read_pages(self.ws, document_id),
                    handles,
                ),
            )

        def on_committed(_stage, _unit, outcome) -> DeterministicUnitResult:
            self.ws = target.workspace
            receipt = getattr(outcome, "receipt", None)
            output = dict(getattr(receipt, "output", None) or {}) if receipt else {}
            coverage = dict(output.get("coverage") or {})
            omitted = [int(p) for p in coverage.get("omitted_pages") or []]
            refs = (
                tuple(receipt.artifact_refs)
                if receipt and getattr(receipt, "artifact_refs", None)
                else (analysis_ref(document_id),)
            )
            if coverage.get("state") == "partial" and omitted:
                total = len(coverage.get("analyzed_pages") or []) + len(omitted)
                pages_label = ", ".join(str(p) for p in omitted)
                message = (
                    f"'{self._title(document_id)}': {len(omitted)} of {total} "
                    f"page{'s' if len(omitted) != 1 else ''} produced no fields "
                    f"(page{'s' if len(omitted) != 1 else ''} {pages_label}; "
                    "supplied_not_read)."
                )
                self.warn(message)
                self.task_detail(task, message)
            else:
                self.task_detail(
                    task,
                    f"{self._title(document_id)}: read {int(output.get('records') or 0)} "
                    f"record{'s' if int(output.get('records') or 0) != 1 else ''}.",
                )
            self.task_status(task, "completed")
            return DeterministicUnitResult("succeeded", refs)

        return BoundUnitPipeline(
            request=request,
            context_provider=context_provider,
            context_identity_provider=lambda manifest: self.context_resolver.execution_identity(
                capability, manifest
            ),
            target=target,
            on_committed=on_committed,
        )

    def _reset_master_once(self, document_type: str, scope: dict) -> None:
        """Discard a type's master the first time this run re-reads it.

        ``revise_vocabulary`` rebuilds rather than appends, and the difference
        matters: reading the type from the start in order is what keeps
        ``introduced_at`` meaningful and the late-field sweep bounded, where
        appending to an existing master would leave indices that no longer
        describe what any document was asked. That does not fail — it makes the
        sweep run over the wrong set, silently.

        Once per type per run, recorded on the run so a resumed pass appends to
        what it has already rebuilt rather than discarding it a second time and
        renumbering the documents it just read.
        """

        if document_capabilities.vocabulary_mode(scope) != "rebuild":
            return
        state = self.run.setdefault("document_analysis", {})
        rebuilt = state.setdefault("vocabulary_rebuilt", [])
        if document_type in rebuilt:
            return
        document_masters.reset(self.ws, document_type)
        rebuilt.append(document_type)
        self.save()
        self.warn(
            f"Rebuilding the vocabulary for '{document_type}': every document of "
            "this type is re-read in order, and the schema is stamped from what "
            "that pass produces."
        )

    def _prepared_read_media(
        self, document_id: str, specs: list[dict]
    ) -> tuple[list[dict], str | None]:
        """Prepare the document's visually-routed pages for the read.

        Optional by design and by measurement: most evidence is digital and
        routes no page here. What is not optional is that a scanned page, where
        one exists, reaches the same call as the text — a fully scanned
        confirmation would otherwise contribute nothing and produce no records,
        silently, and the commoner case is worse: a mostly-digital PDF read for
        everything except the page the signature is on.
        """

        handles: list[dict] = []
        for spec in specs:
            if spec.get("unsupported_reason"):
                # An unreadable page must be stated rather than skipped. The
                # ``.docx`` image-only case still reports
                # ``document_visual_source_unsupported``.
                return [], str(spec["unsupported_reason"])
            try:
                prepared = document_media.prepare_document_page(
                    self.ws, document_id, int(spec.get("page") or 0)
                )
            except document_media.MediaPreparationError as error:
                return [], (
                    f"Page {spec.get('page')} could not be prepared for reading: "
                    f"{error}"
                )
            handles.extend(dict(item) for item in prepared)
        return handles, None

    def _bind_schema_stamp(
        self,
        subject: Workspace,
        run: dict,
        capability: workflow.Capability,
        stage: dict,
        unit: dict,
    ) -> BoundUnitPipeline | DeterministicUnitResult:
        """Write one finished master into a schema. No model turn.

        The stamp is a dependent capability rather than the last unit of the
        read, and the reason is the one Phase 3 already paid for: units within a
        stage execute in sorted id order, so a capability holding both the
        readings and the freeze would bind the freeze first and read back
        nothing.
        """

        self.ws = subject
        # ``input_payload`` does not reach a binder — the scheduler stores only
        # kind, title, parent_refs and input_sha1 — so the stamp recovers its
        # type from the parents it was expanded against. Those *are* the
        # documents whose reading built the master, which makes the recovery
        # exact rather than a re-derivation that could name a different type.
        read_parents = [
            str(ref).split(":", 1)[1]
            for ref in unit.get("parent_refs") or []
            if str(ref).startswith("document:")
        ]
        document_type = next(
            (
                document_classification.document_type(self.ws, document_id)
                for document_id in read_parents
                if document_classification.document_type(self.ws, document_id)
            ),
            "",
        )
        if not document_type:
            return DeterministicUnitResult(
                "awaiting_confirmation",
                (),
                "This stamp names no document type: none of the documents it was "
                "expanded against carries one.",
            )
        master = document_masters.master(self.ws, document_type)
        read = [str(value) for value in master.get("documents_read") or []]
        if not document_masters.schema_fields(master):
            return DeterministicUnitResult(
                "awaiting_confirmation",
                (),
                f"No document of '{document_type}' was read, so it has no "
                "vocabulary to stamp.",
            )
        task = self.add_task(
            "document_schemas", "workflow:document_schemas", "Document schema"
        )
        target = DocumentStampExecutorTarget(self.ws, self.run["id"], document_type)
        request = UnitPipelineRequest(
            capability_id=capability.id,
            unit_id=unit["id"],
            worker_id=None,
            executor_id="documents.stamp",
            unit_input={
                "kind": unit.get("kind"),
                "input_sha1": unit.get("input_sha1"),
                "parent_refs": list(unit.get("parent_refs") or []),
                "document_type": document_type,
                "documents_read": read,
                "master_ref": str(master.get("master_ref") or ""),
            },
            activity={
                "artifact_refs": list(unit.get("parent_refs") or []),
                "document_ids": read,
                "task_id": task["id"],
            },
            expected_revision=self.ws.revision,
            # The documents the vocabulary was read from. A schema is a claim
            # about them, so replacing one under this commit is a real conflict
            # rather than a race to ignore.
            expected_parents=parent_hashes(
                self.ws, [document_ref(document_id) for document_id in read]
            ),
            capability_definition_hash=workflow.capability_definition_hash(capability),
            approval_kind=None,
            proposal_reference=unit.get("proposal_sidecar"),
            receipt_reference=unit.get("receipt_sidecar"),
        )
        return self._commit_stamp(unit, request, target, {"document_type": document_type})

    def _commit_stamp(
        self,
        unit: dict,
        request: UnitPipelineRequest,
        target: DocumentStampExecutorTarget,
        proposal: dict,
    ) -> DeterministicUnitResult:
        """Commit a stamp through the shared pipeline, with no model.

        Through ``commit_local`` rather than as a bare file write, so it keeps
        the same proposal-before-mutation, reconciliation and receipt guarantees
        a model-backed unit gets — the shape the freeze binder already used when
        its samples agreed.
        """

        if self.unit_pipeline is None:
            raise WorkspaceError(
                "The document composition requires a UnitPipeline to commit."
            )

        def record(field: str):
            def persist(reference) -> None:
                unit[field] = dict(reference)
                self.save()

            return persist

        outcome = self.unit_pipeline.commit_local(
            request,
            proposal=proposal,
            target=target,
            origin="master_stamp",
            on_proposal_persisted=record("proposal_sidecar"),
            on_receipt_persisted=record("receipt_sidecar"),
        )
        receipt = getattr(outcome, "receipt", None)
        held = list(((getattr(receipt, "output", None) or {}).get("held_fields") or []))
        if held:
            sources = sorted(
                {
                    self._title(str(item.get("source_document_id") or ""))
                    for item in held
                    if str(item.get("source_document_id") or "")
                }
            )
            source_note = f" from {', '.join(sources)}" if sources else ""
            self.warn(
                f"Schema '{target.document_type}' held {counted(len(held), 'candidate field')}"
                f"{source_note} for auditor review; schema version left unchanged."
            )
        return DeterministicUnitResult(
            "succeeded", (f"document_schema:{target.document_type}",)
        )


    # ------------------------------- documents.analysis_groups_merged
    def _prepare_group_merge_plan(self) -> None:
        """Partition settled chunk proposals into merge groups when they exceed one reduction."""
        scope = workflow_scope(self.run)
        forced = str(scope.get("generation_mode") or "") == "force_regenerate"
        try:
            budget = max(
                1,
                int(
                    scope.get("reduction_budget_characters")
                    or GROUP_MERGE_BUDGET_CHARACTERS
                ),
            )
        except (TypeError, ValueError):
            budget = GROUP_MERGE_BUDGET_CHARACTERS
        planned: dict[str, list[dict]] = {}
        for document_id in document_capabilities._prose_documents(self.ws, scope):
            if not forced and document_capabilities.has_usable_analysis(
                self.ws, document_id
            ):
                continue
            chunks = analysis_unit_specs(self.ws, document_id, scope)
            analyses, _ = self._chunk_analyses(document_id, chunks)
            if not analyses or all(
                item.get("analysis_profile") == "structured" for item in analyses
            ):
                continue
            outline = document_outline.load_outline(self.ws, document_id)
            groups = plan_document_groups(
                analyses, max_characters=budget, outline=outline
            )
            if groups:
                planned[document_id] = groups
        workflow_state = self.run.setdefault("workflow", {})
        current_scope = dict(workflow_state.get("scope") or {})
        if current_scope.get("document_analysis_groups") != planned:
            current_scope["document_analysis_groups"] = planned
            workflow_state["scope"] = current_scope
            self.save()

    def _group_digests(
        self, document_id: str, planned_groups: list[dict]
    ) -> list[dict]:
        """Read settled group-merge proposals for one document in stable group order."""
        digests: list[dict] = []
        for group in planned_groups:
            group_id = str(group.get("group_id") or "")
            if not group_id:
                continue
            unit_id = semantic_unit_id("document_group", document_id, group_id)
            try:
                payload = self.sidecars.load_proposal(unit_id)
            except WorkspaceError:
                payload = None
            proposal = (payload or {}).get("proposal")
            if isinstance(proposal, dict) and proposal.get("summary_markdown"):
                digests.append(dict(proposal))
        return digests

    def _bind_group(
        self,
        subject: Workspace,
        run: dict,
        capability: workflow.Capability,
        stage: dict,
        unit: dict,
    ) -> BoundUnitPipeline | DeterministicUnitResult:
        """Bind one intermediate group-consolidation unit as proposal-only."""
        self.ws = subject
        document_id = self._parent(unit, "document")
        scope = workflow_scope(self.run)
        planned_groups = list(
            (scope.get("document_analysis_groups") or {}).get(document_id) or []
        )
        group = next(
            (
                item
                for item in planned_groups
                if semantic_unit_id(
                    "document_group", document_id, str(item.get("group_id") or "")
                )
                == str(unit["id"])
            ),
            None,
        )
        if group is None:
            return DeterministicUnitResult(
                "skipped",
                (),
                "This document consolidation group is no longer planned.",
            )
        group_id = str(group["group_id"])
        chunks = analysis_unit_specs(self.ws, document_id, scope)
        analyses, _ = self._chunk_analyses(document_id, chunks)
        wanted = {str(cid) for cid in group.get("chunk_ids") or []}
        group_analyses = [
            item for item in analyses if str(item.get("chunk_id") or "") in wanted
        ]
        if not group_analyses:
            return DeterministicUnitResult(
                "skipped",
                (),
                "No analyzed chunks were available for this consolidation group.",
            )
        pages = sorted(
            {
                int(page)
                for item in group_analyses
                for page in item.get("pages") or []
            }
        )
        page_label = (
            f"pages {pages[0]}–{pages[-1]}"
            if len(pages) > 1
            else (f"page {pages[0]}" if pages else group_id)
        )
        task = self.add_task(
            "document_groups",
            "workflow:document_groups",
            "Document group consolidation",
        )

        def context_provider():
            return resolve_context(
                self,
                self.context_resolver,
                capability,
                unit,
                document_reduction_scope(self.ws, document_id, group_analyses),
            )

        def on_committed(_stage, _unit, _outcome) -> DeterministicUnitResult:
            self.task_detail(
                task,
                f"{self._title(document_id)}: consolidated {page_label} "
                f"({len(group_analyses)} sections).",
            )
            self.task_status(task, "completed")
            return DeterministicUnitResult(
                "succeeded",
                (f"document_group:{document_id}:{group_id}",),
            )

        return BoundUnitPipeline(
            request=UnitPipelineRequest(
                capability_id=capability.id,
                unit_id=unit["id"],
                worker_id=self._reading_worker_id(GROUP_MERGE_WORKER_ID),
                executor_id=None,
                unit_input={
                    "kind": unit.get("kind"),
                    "input_sha1": unit.get("input_sha1"),
                    "parent_refs": list(unit.get("parent_refs") or []),
                    "document_id": document_id,
                    "group_id": group_id,
                    "chunk_ids": [
                        str(item.get("chunk_id") or "") for item in group_analyses
                    ],
                    "pages": pages,
                    **(
                        {"section_titles": list(group.get("section_titles") or [])}
                        if group.get("section_titles")
                        else {}
                    ),
                    **(
                        {"parent_path": list(group.get("parent_path") or [])}
                        if group.get("parent_path")
                        else {}
                    ),
                },
                activity={
                    "artifact_refs": list(unit.get("parent_refs") or []),
                    "document_ids": [document_id],
                    "task_id": task["id"],
                    "page_ranges": pages,
                },
                expected_revision=self.ws.revision,
                expected_parents={},
                capability_definition_hash=workflow.capability_definition_hash(
                    capability
                ),
                approval_kind=None,
                proposal_reference=unit.get("proposal_sidecar"),
                receipt_reference=None,
            ),
            context_provider=context_provider,
            context_identity_provider=lambda manifest: self.context_resolver.execution_identity(
                capability, manifest
            ),
            target=None,
            approval_provider=None,
            readiness_provider=None,
            on_committed=on_committed,
        )

    def _bind_reduction(
        self,
        subject: Workspace,
        run: dict,
        capability: workflow.Capability,
        stage: dict,
        unit: dict,
    ) -> BoundUnitPipeline | DeterministicUnitResult:
        """Bind one document's reduction unit to the shared pipeline.

        The reduction's only input is the chunk proposals this run persisted, read
        back from their sidecars in stable chunk order. A document whose chunks
        all failed has nothing to consolidate and settles for auditor attention
        rather than failing the run.
        """
        self.ws = subject
        document_id = self._parent(unit, "document")
        extracted = analyzable(self.ws, document_id)
        if extracted is None:
            return self._unreadable_document(document_id)
        scope = workflow_scope(self.run)
        chunks = analysis_unit_specs(self.ws, document_id, scope)
        analyses, missing = self._chunk_analyses(document_id, chunks)
        if not analyses:
            return DeterministicUnitResult(
                "awaiting_confirmation",
                (),
                "No source chunk of this document was analyzed successfully.",
            )
        planned_groups = list(
            (scope.get("document_analysis_groups") or {}).get(document_id) or []
        )
        group_digests = (
            self._group_digests(document_id, planned_groups) if planned_groups else []
        )
        reduction_inputs = group_digests if group_digests else analyses
        group_to_leaf_ids = {
            str(digest.get("group_id") or digest.get("chunk_id") or ""): [
                str(cid) for cid in digest.get("chunk_ids") or [] if str(cid)
            ]
            for digest in group_digests
        }
        # A planned group with no digest is a group whose merge failed (or was
        # skipped). Its chunks were analysed but never consolidated, which is a
        # different fact from running out of merge budget, and coverage must
        # say which one happened. When no digest survived at all the reduction
        # falls back to the leaf analyses, so nothing is attributed to a group.
        failed_group_chunk_ids: set[str] = (
            {
                str(cid)
                for group in planned_groups
                if str(group.get("group_id") or "") not in group_to_leaf_ids
                for cid in group.get("chunk_ids") or []
                if str(cid)
            }
            if group_digests
            else set()
        )
        task = self.add_task(
            "document_analysis", "workflow:document_analysis", "Document analysis"
        )
        target = DocumentAnalysisExecutorTarget(
            self.ws,
            self.run["id"],
            document_id,
            extracted=extracted,
            action=self.action(),
        )
        expected = parent_hashes(self.ws, [document_ref(document_id)])
        document_analysis.set_run_state(
            self.ws, document_id, "analyzing", run_id=self.run["id"]
        )

        request = UnitPipelineRequest(
            capability_id=capability.id,
            unit_id=unit["id"],
            worker_id=self._reading_worker_id(REDUCTION_WORKER_ID),
            executor_id="documents.analysis",
            unit_input={
                "kind": unit.get("kind"),
                "input_sha1": unit.get("input_sha1"),
                "parent_refs": list(unit.get("parent_refs") or []),
                "chunk_ids": [
                    str(item.get("chunk_id") or "") for item in reduction_inputs
                ],
                "generation_profiles": self._generation_profiles(analyses),
                "prepared_media_set_hashes": sorted(
                    {
                        str(item.get("prepared_media_set_hash") or "")
                        for item in analyses
                        if item.get("prepared_media_set_hash")
                    }
                ),
            },
            activity={
                "artifact_refs": list(unit.get("parent_refs") or []),
                "document_ids": [document_id],
                "task_id": task["id"],
            },
            expected_revision=self.ws.revision,
            expected_parents=expected,
            capability_definition_hash=workflow.capability_definition_hash(capability),
            # A generated analysis is never approved into evidence by the agent:
            # it lands as generated content awaiting auditor review, which is the
            # separate ``documents.analysis_reviewed`` outcome.
            approval_kind=None,
            proposal_reference=unit.get("proposal_sidecar"),
            receipt_reference=unit.get("receipt_sidecar"),
        )

        def context_provider():
            return resolve_context(
                self,
                self.context_resolver,
                capability,
                unit,
                document_reduction_scope(self.ws, document_id, reduction_inputs),
            )

        full_citations_by_id: dict[str, dict] = {}
        for item in analyses:
            for raw_citation in item.get("citations") or []:
                if not isinstance(raw_citation, dict):
                    continue
                cid = str(raw_citation.get("id") or "")
                if cid and cid not in full_citations_by_id:
                    full_citations_by_id[cid] = dict(raw_citation)

        accepted_state: dict[str, object] = {}

        def accept(proposal):
            """Complete the proposal before it becomes the accepted commit input.

            Coverage is computed from the lineage of chunks that actually
            reached this reduction (``proposal['chunk_ids']``, expanded through
            any intermediate group digests), not merely every chunk mapped
            upstream, so any chunk omitted by merge budget is reported honestly
            as ``merge_budget`` rather than claimed covered. Full citation
            excerpts and hashes are re-attached by id here after compact
            reduction. The completed proposal is re-persisted before the
            executor sees it, so a resume commits exactly what was accepted.
            """
            raw_included = proposal.get("chunk_ids")
            if raw_included:
                included_chunk_ids: set[str] = set()
                for raw_cid in raw_included:
                    cid = str(raw_cid or "")
                    if not cid:
                        continue
                    if cid in group_to_leaf_ids:
                        included_chunk_ids.update(group_to_leaf_ids[cid])
                    else:
                        included_chunk_ids.add(cid)
            elif proposal.get("chunk_id"):
                cid = str(proposal.get("chunk_id"))
                included_chunk_ids = set(group_to_leaf_ids.get(cid) or [cid])
            else:
                included_chunk_ids = {
                    str(item.get("chunk_id") or "")
                    for item in analyses
                    if str(item.get("chunk_id") or "")
                }
            coverage = self._coverage(
                document_id,
                extracted,
                chunks,
                analyses,
                missing,
                included_chunk_ids=included_chunk_ids,
                failed_group_chunk_ids=failed_group_chunk_ids,
            )
            accepted_state["coverage"] = coverage
            accepted_state["supplied_count"] = len(included_chunk_ids)
            reattached_citations: list[dict] = []
            for raw_citation in proposal.get("citations") or []:
                if not isinstance(raw_citation, Mapping):
                    continue
                cid = str(raw_citation.get("id") or "")
                full = full_citations_by_id.get(cid)
                if full is None:
                    raise WorkspaceError(
                        f"Validated reduction citation '{cid}' could not be resolved "
                        "against analyzed chunks."
                    )
                reattached_citations.append(dict(full))
            reattached_citations = document_analysis.attach_raw_text_offsets(
                reattached_citations, extracted
            )
            included_analyses = [
                item
                for item in analyses
                if str(item.get("chunk_id") or "") in included_chunk_ids
            ] or analyses
            completed = {
                **dict(proposal),
                "citations": reattached_citations,
                "coverage": coverage,
                "generation_profiles": self._generation_profiles(included_analyses),
                "prepared_media_set_hash": self._prepared_media_set_hash(
                    included_analyses
                ),
                "vision_used": any(
                    item.get("modality") == "image" for item in included_analyses
                )
                or any(
                    str(citation.get("evidence_kind") or "")
                    == "model_generated_transcription"
                    for citation in reattached_citations
                ),
            }
            if str(proposal.get("analysis_profile") or "") == "structured":
                records = list(proposal.get("records") or [])
                completed.update(
                    summary_markdown=document_analysis.render_structured_summary(
                        records,
                        str((proposal.get("schema_ref") or {}).get("document_type") or ""),
                    ),
                    summary_origin="structured_evidence",
                    audit_notes_markdown=document_analysis.render_structured_audit_notes(
                        included_analyses
                    ),
                )
            return completed

        def on_committed(_stage, _unit, outcome) -> DeterministicUnitResult:
            self.ws = target.workspace
            document_analysis.set_run_state(self.ws, document_id, "idle")
            self._prune_section_notes(document_id, chunks, scope)
            document_analysis.repair_status(self.ws, document_id)
            self.emit(
                "workspace_changed",
                {"kind": "document_analysis", "id": document_id},
            )
            refs = tuple(outcome.receipt.artifact_refs) if outcome.receipt else ()
            self.record_artifact(
                "document_analysis",
                document_id,
                str((outcome.receipt.output if outcome.receipt else {}).get("analysis_id") or ""),
                "created",
                task,
            )
            coverage = accepted_state.get("coverage")
            if not isinstance(coverage, dict):
                saved = document_analysis.active_analysis(self.ws, document_id) or {}
                coverage = saved.get("coverage") or self._coverage(
                    document_id, extracted, chunks, analyses, missing
                )
            text_only_visual = list(coverage.get("visual_layout_text_only_pages") or [])
            if text_only_visual:
                pages_label = ", ".join(str(p) for p in text_only_visual)
                self.warn(
                    f"'{self._title(document_id)}': visual-layout "
                    f"page{'s' if len(text_only_visual) != 1 else ''} {pages_label} "
                    "analyzed as text only because no vision profile is configured "
                    "(visual_layout_text_only)."
                )
            if coverage.get("state") != "complete":
                omitted_count = len(coverage.get("omitted_pages") or [])
                total_pages = len(coverage.get("analyzed_pages") or []) + omitted_count
                reasons = self._coverage_reason_summary(coverage.get("omissions") or [])
                reason_suffix = f" ({reasons})" if reasons else ""
                message = (
                    f"'{self._title(document_id)}': {omitted_count} of {total_pages} "
                    f"pages left out of the summary{reason_suffix}."
                )
                self.warn(message)
                self.task_detail(task, message)
                self.task_status(task, "completed")
                return DeterministicUnitResult(
                    "awaiting_confirmation", refs, PARTIAL_COVERAGE
                )
            supplied_count = int(
                accepted_state.get("supplied_count")
                or len(coverage.get("included_chunk_ids") or [])
                or len(analyses)
            )
            self.task_detail(
                task,
                f"{self._title(document_id)}: consolidated {supplied_count} analyzed "
                f"section{'s' if supplied_count != 1 else ''}.",
            )
            self.task_status(task, "completed")
            return DeterministicUnitResult("succeeded", refs)

        if analyses and all(
            item.get("analysis_profile") == "structured" for item in analyses
        ):
            # Structured facts are already typed against the document's schema,
            # so consolidating them is a local concatenation. Paying for a model
            # turn here would only paraphrase evidence that is already exact.
            records = [
                record
                for item in analyses
                for record in item.get("records") or []
            ]
            # Bound here rather than echoed back by the worker, for the same
            # reason every other derived value is: a model transcribing a stamp
            # it cannot verify adds no evidence and one failure mode. The
            # interlock that proves the extraction used *this* schema is
            # stronger and already in place — the schema descriptor travels in
            # the unit input, so a re-derived schema moves the unit's input hash
            # and the chunks re-expand rather than being reduced under fields
            # they never saw.
            document_type = document_classification.document_type(self.ws, document_id)
            schema = document_schemas.load_schema(self.ws, document_type)
            if schema is None:
                return DeterministicUnitResult(
                    "awaiting_confirmation",
                    (),
                    f"No schema is current for '{document_type}'.",
                )
            proposal = {
                "analysis_profile": "structured",
                "schema_ref": {
                    "document_type": schema["document_type"],
                    "schema_version": schema["schema_version"],
                    "schema_hash": schema["schema_hash"],
                },
                "records": records,
                "summary_markdown": "",
                "audit_notes_markdown": "",
                "derived_text_markdown": "",
                "citations": [
                    dict(citation)
                    for item in analyses
                    for citation in item.get("citations") or []
                    if isinstance(citation, dict)
                ],
                "chunk_ids": [str(item.get("chunk_id") or "") for item in analyses],
            }
            return self._commit_reduction(
                unit,
                request,
                target,
                accept(proposal),
                on_committed,
                origin="structured_reduction",
            )

        if len(reduction_inputs) == 1:
            # Consolidating one chunk analysis (or one surviving group digest)
            # into a document analysis is the identity, so spending a provider
            # turn on it would buy nothing. The commit still goes through the
            # same executor with the same proposal-before-mutation,
            # reconciliation, and receipt guarantees, and folds through the same
            # post-commit callback.
            return self._commit_reduction(
                unit, request, target, accept(reduction_inputs[0]), on_committed
            )

        return BoundUnitPipeline(
            request=request,
            context_provider=context_provider,
            context_identity_provider=lambda manifest: self.context_resolver.execution_identity(
                capability, manifest
            ),
            target=target,
            approval_provider=accept,
            readiness_provider=None,
            on_committed=on_committed,
        )

    def _commit_reduction(
        self,
        unit: dict,
        request: UnitPipelineRequest,
        target: DocumentAnalysisExecutorTarget,
        proposal: dict,
        on_committed,
        *,
        origin: str = "single_chunk_reduction",
    ) -> DeterministicUnitResult:
        """Commit a locally derived reduction through the shared pipeline."""

        if self.unit_pipeline is None:
            raise WorkspaceError(
                "The document composition requires a UnitPipeline to commit."
            )

        def record(field: str):
            def persist(reference) -> None:
                unit[field] = dict(reference)
                self.save()

            return persist

        outcome = self.unit_pipeline.commit_local(
            request,
            proposal=proposal,
            target=target,
            origin=origin,
            on_proposal_persisted=record("proposal_sidecar"),
            on_receipt_persisted=record("receipt_sidecar"),
        )
        return on_committed(None, unit, outcome)

    def _chunk_analyses(
        self, document_id: str, chunks: list[dict]
    ) -> tuple[list[dict], list[dict]]:
        """Read settled section notes (from durable storage) and run-local proposals in source order.

        Standard text units resolve first from durable section notes persisted
        under ``Documents/.analysis/<id>/sections/<unit_text_sha>.json`` so
        unchanged units reused across runs supply their validated notes and
        citations without a run-local proposal sidecar; if a reused note moved
        to a new ordinal ``chunk_id``, its citations are re-prefixed cleanly to
        guarantee global uniqueness. Visual-page and structured units continue
        reading from run-local proposal sidecars.
        """
        analyses: list[dict] = []
        missing: list[dict] = []
        source_sha1 = self._document_source_sha1(document_id)
        for chunk in chunks:
            if (
                str(chunk.get("kind") or "") == "document_chunk_analysis"
                and str(chunk.get("unit_text_sha") or "")
            ):
                unit_text_sha = str(chunk["unit_text_sha"])
                cache_key, *_ = self._section_note_identity(chunk)
                durable = document_analysis.load_section_note(
                    self.ws,
                    document_id,
                    unit_text_sha,
                    cache_key=cache_key,
                )
                if isinstance(durable, dict) and durable.get("summary_markdown"):
                    current_chunk_id = str(chunk.get("id") or "")
                    if current_chunk_id and str(durable.get("chunk_id") or "") != current_chunk_id:
                        durable = reprefix_section_note(durable, current_chunk_id)
                    else:
                        durable = dict(durable)
                    relocated = self._relocated_note(durable, chunk, source_sha1)
                    if relocated is not None:
                        if source_sha1 and str(durable.get("source_sha1") or "") != source_sha1:
                            # Reused across a replacement: every citation
                            # resolved in this version, so the note is now
                            # confirmed against it, and search may index it.
                            relocated = {**relocated, "source_sha1": source_sha1}
                            document_analysis.save_section_note(
                                self.ws, document_id, relocated
                            )
                        analyses.append(relocated)
                        continue
            try:
                payload = self.sidecars.load_proposal(
                    self._map_unit_id(document_id, chunk)
                )
            except WorkspaceError:
                payload = None
            proposal = (payload or {}).get("proposal")
            # A structured chunk that genuinely carried no record is complete,
            # not missing: an empty ``records`` array is the truthful answer for
            # a page of prose inside a transaction document, and treating it as
            # a gap would report coverage the extraction did not actually lack.
            structured_ready = (
                isinstance(proposal, dict)
                and proposal.get("analysis_profile") == "structured"
                and "records" in proposal
            )
            if not isinstance(proposal, dict) or not (
                proposal.get("summary_markdown") or structured_ready
            ):
                missing.append(chunk)
                continue
            analyses.append(dict(proposal))
        return analyses, missing

    def _generation_profiles(self, analyses: list[dict]) -> list[dict]:
        profiles = self.run.get("model_profiles") or {}
        keys = {
            "vision" if item.get("modality") == "image" else "text"
            for item in analyses
        }
        if len(analyses) > 1:
            keys.add("text")
        return [
            {
                key: profile.get(key)
                for key in (
                    "name",
                    "provider",
                    "model",
                    "capabilities",
                    "configuration_source",
                    "profile_hash",
                )
            }
            for name in ("text", "vision")
            if name in keys
            for profile in [dict(profiles.get(name) or {})]
        ]

    @staticmethod
    def _prepared_media_set_hash(analyses: list[dict]) -> str:
        values = sorted(
            {
                str(item.get("prepared_media_set_hash") or "")
                for item in analyses
                if item.get("prepared_media_set_hash")
            }
        )
        if not values:
            return ""
        return values[0] if len(values) == 1 else workflow.canonical_sha256(values)

    @staticmethod
    def _coverage_reason_summary(omissions: list[dict]) -> str:
        labels_by_reason = {
            "merge_budget": "merge budget",
            GROUP_MERGE_FAILED: "group consolidation failed",
            "page_limit": "configured page limit",
            "visual_page_limit_reached": "visual page limit",
            DOCUMENT_REQUIRES_VISION: "vision model required",
            DOCUMENT_VISUAL_SOURCE_UNSUPPORTED: "unsupported visual source",
            VISUAL_PREPARATION_FAILED: "visual preparation failed",
            "vision_request_rejected": "vision request rejected",
            "map_unit_failed": "chunk analysis failed",
            "supplied_not_read": "no fields extracted from supplied page",
        }
        seen: list[str] = []
        for item in omissions:
            code = str(item.get("reason") or "")
            label = labels_by_reason.get(code, code.replace("_", " "))
            if label and label not in seen:
                seen.append(label)
        return ", ".join(seen)

    def _coverage(
        self,
        document_id: str,
        extracted: dict,
        chunks: list[dict],
        analyses: list[dict],
        missing: list[dict],
        *,
        included_chunk_ids: set[str] | None = None,
        failed_group_chunk_ids: set[str] | None = None,
    ) -> dict:
        included_analyses = [
            item
            for item in analyses
            if included_chunk_ids is None
            or str(item.get("chunk_id") or "") in included_chunk_ids
        ]
        omitted_by_merge = [
            item
            for item in analyses
            if included_chunk_ids is not None
            and str(item.get("chunk_id") or "") not in included_chunk_ids
        ]
        text_analyzed_pages = sorted(
            {
                int(page)
                for item in included_analyses
                if item.get("modality") != "image"
                for page in item.get("pages") or []
            }
        )
        vision_analyzed_pages = sorted(
            {
                int(page)
                for item in included_analyses
                if item.get("modality") == "image"
                for page in item.get("pages") or []
            }
        )
        analyzed_pages = sorted(
            {int(page) for item in included_analyses for page in item.get("pages") or []}
        )
        analyzed_set = set(analyzed_pages)
        omissions: list[dict] = []
        seen_omissions: set[tuple[int, str]] = set()

        def _record_omission(page_no: int, reason: str) -> None:
            if page_no in analyzed_set:
                return
            key = (page_no, reason)
            if key in seen_omissions:
                return
            seen_omissions.add(key)
            omissions.append({"page": page_no, "reason": reason})

        failed_groups = failed_group_chunk_ids or set()
        for item in omitted_by_merge:
            reason = (
                GROUP_MERGE_FAILED
                if str(item.get("chunk_id") or "") in failed_groups
                else "merge_budget"
            )
            for page in item.get("pages") or []:
                _record_omission(int(page), reason)

        vision_profile = dict(
            (self.run.get("model_profiles") or {}).get("vision") or {}
        )
        for chunk in missing:
            unit_error = self._unit_error(
                self._map_unit_id(document_id, chunk)
            )
            reason = (
                DOCUMENT_VISUAL_SOURCE_UNSUPPORTED
                if chunk.get("unsupported_reason")
                else DOCUMENT_REQUIRES_VISION
                if chunk.get("modality") == "image"
                and (
                    not vision_profile.get("configured")
                    or "vision"
                    not in (vision_profile.get("capabilities") or [])
                )
                else VISUAL_PREPARATION_FAILED
                if str(unit_error).startswith(VISUAL_PREPARATION_FAILED)
                else "vision_request_rejected"
                if str(unit_error).startswith("vision_request_rejected")
                else "map_unit_failed"
            )
            for page in chunk.get("pages") or [chunk["page"]]:
                _record_omission(int(page), reason)

        scope = workflow_scope(self.run)
        limit = page_limit(scope)
        if limit:
            eligible_text_pages = [
                int(page.get("page") or 0)
                for page in extracted.get("pages") or []
                if not bool(page.get("image_only"))
                and not bool(page.get("no_usable_text_no_image"))
                and bool(str(page.get("text") or ""))
            ]
            for page_no in eligible_text_pages[limit:]:
                _record_omission(page_no, "page_limit")

        vision_configured = bool(
            vision_profile.get("configured")
            and "vision" in (vision_profile.get("capabilities") or [])
        )
        suffix = str(extracted.get("source_suffix") or "")
        visual_candidates = [
            int(page.get("page") or 0)
            for page in extracted.get("pages") or []
            if (
                bool(page.get("image_only"))
                or (
                    suffix == ".pdf"
                    and bool(page.get("no_usable_text_no_image"))
                )
                or (
                    suffix == ".pdf"
                    and vision_configured
                    and document_service.is_visual_layout_page(page)
                )
                or document_id
                in set(scope.get("full_visual_document_ids") or [])
            )
        ]
        # Standalone image suffixes live in the document service; avoid an
        # import cycle in document_media by checking the stable set here.
        if suffix in {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp"}:
            visual_candidates = [
                int(page.get("page") or 0)
                for page in extracted.get("pages") or []
            ]
        visual_limit = visual_page_limit(scope)
        for page in visual_candidates[visual_limit:]:
            _record_omission(page, "visual_page_limit_reached")
        doc_scope = corpus_scope(self.ws, scope)
        _, run_withheld = transcription_plan(self.ws, doc_scope.document_ids, scope)
        for item in run_withheld:
            if str(item.get("document_id")) == str(document_id):
                _record_omission(int(item["page"]), "visual_page_limit_reached")
        omitted_pages = sorted(
            {item["page"] for item in omissions} - analyzed_set
        )
        visual_layout_text_only_pages = sorted(
            int(page.get("page") or 0)
            for page in extracted.get("pages") or []
            if document_service.is_visual_layout_page(page)
            and not document_service.page_has_transcript(page)
            and int(page.get("page") or 0) in analyzed_set
            and int(page.get("page") or 0) not in set(vision_analyzed_pages)
        )
        return {
            "state": "partial" if omitted_pages else "complete",
            "analyzed_pages": analyzed_pages,
            "text_analyzed_pages": text_analyzed_pages,
            "vision_analyzed_pages": vision_analyzed_pages,
            "omitted_pages": omitted_pages,
            "omissions": omissions,
            "included_chunk_ids": sorted(
                str(item.get("chunk_id") or "")
                for item in included_analyses
                if str(item.get("chunk_id") or "")
            ),
            "reason": "partial_coverage" if omitted_pages else None,
            **(
                {
                    "visual_layout_text_only": True,
                    "visual_layout_text_only_pages": visual_layout_text_only_pages,
                    "notes": [
                        {"page": page_no, "reason": "visual_layout_text_only"}
                        for page_no in visual_layout_text_only_pages
                    ],
                }
                if visual_layout_text_only_pages
                else {}
            ),
        }

    def _unit_error(self, unit_id: str) -> str:
        for stage in (self.run.get("workflow") or {}).get("stages") or []:
            for unit in stage.get("units") or []:
                if str(unit.get("id")) == unit_id:
                    return str(unit.get("error") or "")
        return ""

    # ------------------------------------- documents.analysis_reviewed
    def _bind_review(
        self,
        subject: Workspace,
        run: dict,
        capability: workflow.Capability,
        stage: dict,
        unit: dict,
    ) -> DeterministicUnitResult:
        """Deterministic execution for ``documents.analysis_reviewed``.

        Nothing the agent does can satisfy this outcome. A generated summary is
        not evidence that a control operated, so the unit records that the
        analysis is awaiting the auditor's own review decision and settles as
        ``awaiting_confirmation`` — never as succeeded.
        """
        self.ws = subject
        document_id = self._parent(unit, "document")
        task = self.add_task(
            "document_review", "workflow:document_review", "Document analysis review"
        )
        self.task_status(task, "running")
        self.task_detail(
            task,
            f"{self._title(document_id)}: generated analysis is awaiting auditor review.",
        )
        self.task_status(task, "completed")
        return DeterministicUnitResult(
            "awaiting_confirmation",
            (analysis_ref(document_id),),
            DOCUMENT_REVIEW_REQUIRED,
        )

    # ------------------------------------------------------------ checkpoint
    def _scope_checkpoint(self) -> None:
        """Settle an ambiguous document scope before any capability fans out.

        The scope is ambiguous only when the request named nothing and the
        workspace holds more planning-relevant documents than the bounded
        fallback analyses. In permission mode that is a question for the auditor;
        in auto mode the bounded deterministic selection stands and is reported as
        a warning, so the run never silently analyses an arbitrary subset.
        """
        state = self.run.setdefault("document_analysis", {})
        if state.get("scope_settled"):
            return
        document_scope = self.scope()
        if document_scope.ambiguity is None:
            return
        state["scope_settled"] = True
        if self.run.get("mode") != "permission":
            self.warn(document_scope.ambiguity)
            self.save()
            return
        interaction = next(
            (
                item
                for item in self.run.get("interactions") or []
                if item.get("type") == "document_scope"
                and item.get("status") == "pending"
            ),
            None,
        )
        eligible = sorted(str(item.get("id")) for item in self.ws.documents)
        if interaction is None:
            interaction = {
                "id": f"int_{uuid.uuid4().hex[:12]}",
                "action_id": "workflow:document_scope",
                "type": "document_scope",
                "prompt": (
                    "Which documents should the analysis cover? "
                    f"Choose up to {MAX_SCOPE_DOCUMENTS}."
                ),
                "options": eligible,
                "payload": {
                    "eligible_documents": eligible,
                    "default_documents": list(document_scope.document_ids),
                    "max_documents": MAX_SCOPE_DOCUMENTS,
                    "reason": document_scope.ambiguity,
                },
                "policy_reason": (
                    "The requested scope is ambiguous and materially changes the "
                    "analysis."
                ),
                "status": "pending",
                "response": None,
                "actor": None,
                "created_at": store.utcnow(),
                "resolved_at": None,
            }
            self.run.setdefault("interactions", []).append(interaction)
            self.run["workflow"]["pending_checkpoint"] = interaction["id"]
            self.save()
            self.emit("checkpoint_request", {"interaction": interaction})
        response = self.runtime.wait_for_interaction(interaction)
        chosen = [
            str(value).strip()
            for value in (response.get("documents") or response.get("options") or [])
            if str(value).strip() in set(eligible)
        ]
        if not chosen:
            text = str(response.get("text") or "")
            chosen = [document_id for document_id in eligible if document_id in text]
        if chosen:
            scope = dict(self.run["workflow"].get("scope") or {})
            scope["document_ids"] = chosen[:MAX_SCOPE_DOCUMENTS]
            self.run["workflow"]["scope"] = scope
        else:
            self.warn(document_scope.ambiguity)
        self.run["workflow"]["pending_checkpoint"] = None
        self.runtime.resolve_interaction(interaction, response)
        self.emit(
            "checkpoint_resolved",
            {"interaction_id": interaction["id"], "count": len(chosen)},
        )

    # ------------------------------------- documents.requirements_registered
    def _bind_requirement_register(
        self,
        subject: Workspace,
        run: dict,
        capability: workflow.Capability,
        stage: dict,
        unit: dict,
    ) -> DeterministicUnitResult:
        """Make the gap assessment's register and its coverage column (zero
        model calls): the register named, else the one made from the source
        regulation's extracted requirements."""
        self.ws = subject
        scope = workflow_scope(self.run)
        task = self.add_task(
            "requirement_register", "workflow:requirement_register", "Requirement register"
        )
        self.task_status(task, "running")
        if scope.get("checklist") and not scope.get("gap_assessment"):
            register_id, _error = document_capabilities._named_register(scope)
            if register_id:
                # A register named for a checklist: it is the checklist once
                # it has a column to answer its requirements in.
                try:
                    register = requirement_registers.make_checklist(self.ws, register_id)
                except WorkspaceError as error:
                    self.task_detail(task, str(error))
                    self.task_status(task, "completed")
                    return DeterministicUnitResult("skipped", (), str(error))
                self.ws = self.ws.reload()
                answer = requirement_registers.answer_columns(register)[0]
                self.task_detail(
                    task, f"{register.get('title')}: to be answered in '{answer['title']}'."
                )
                self.task_status(task, "completed")
                return DeterministicUnitResult(
                    "succeeded", (f"requirement_register:{register['id']}",)
                )
        checklist = document_capabilities.checklist_source(self.ws, scope)
        if checklist is not None:
            # One document and nothing to assess it against: a checklist.
            try:
                register = requirement_registers.checklist_from_document(self.ws, checklist)
            except WorkspaceError as error:
                self.task_detail(task, str(error))
                self.task_status(task, "completed")
                return DeterministicUnitResult("skipped", (), str(error))
            self.ws = self.ws.reload()
            answer = requirement_registers.answer_columns(register)[0]
            self.task_detail(
                task,
                f"{register.get('title')}: "
                f"{counted(len(requirement_registers.items(register)), 'requirement')}, "
                f"to be answered in '{answer['title']}'.",
            )
            self.task_status(task, "completed")
            return DeterministicUnitResult("succeeded", (f"requirement_register:{register['id']}",))
        register, _column, target_ids, _error = resolve_requirement_mapping_scope(self.ws, scope)
        if not target_ids:
            self.task_status(task, "completed")
            return DeterministicUnitResult("blocked", (), "Select the policies to assess against.")
        try:
            if register is None or (register.get("source") or {}).get("complete", True) is False:
                source_id = str(
                    (register or {}).get("source", {}).get("document_id")
                    or scope.get("source_document_id")
                    or ""
                )
                if not source_id:
                    source_id, _ = document_capabilities._regulation_source(self.ws, scope)
                register = requirement_registers.from_document(self.ws, str(source_id or ""))
            column = requirement_registers.gap_column(self.ws, register["id"], target_ids)
        except WorkspaceError as error:
            self.task_detail(task, str(error))
            self.task_status(task, "completed")
            return DeterministicUnitResult("skipped", (), str(error))
        self.ws = self.ws.reload()
        self.task_detail(
            task,
            f"{register.get('title')}: "
            f"{counted(len(requirement_registers.items(register)), 'requirement')}, "
            f"assessed in '{column['title']}'.",
        )
        self.task_status(task, "completed")
        return DeterministicUnitResult("succeeded", (f"requirement_register:{register['id']}",))

    # ------------------------------------------ documents.requirements_mapped
    def _requirement_mapping_identity(self) -> dict[str, str]:
        scope = workflow_scope(self.run)
        existing = scope.get("requirement_mapping_identity")
        if isinstance(existing, Mapping) and existing.get("worker_id"):
            return {
                "worker_id": str(existing.get("worker_id") or REQUIREMENT_MAPPING_WORKER_ID),
                "worker_hash": str(existing.get("worker_hash") or REQUIREMENT_MAPPING_WORKER.definition_hash),
                "prompt_hash": str(existing.get("prompt_hash") or REQUIREMENT_MAPPING_WORKER.prompt_hash),
                "model_profile_hash": str(existing.get("model_profile_hash") or ""),
                "model": str(existing.get("model") or ""),
            }
        text_profile = dict((self.run.get("model_profiles") or {}).get("text") or {})
        return {
            "worker_id": REQUIREMENT_MAPPING_WORKER.worker_id,
            "worker_hash": REQUIREMENT_MAPPING_WORKER.definition_hash,
            "prompt_hash": REQUIREMENT_MAPPING_WORKER.prompt_hash,
            "model_profile_hash": str(text_profile.get("profile_hash") or ""),
            "model": str(text_profile.get("model") or ""),
        }

    def _bind_requirement_mapping(
        self,
        subject: Workspace,
        run: dict,
        capability: workflow.Capability,
        stage: dict,
        unit: dict,
    ) -> BoundUnitPipeline | DeterministicUnitResult:
        """Bind one register requirement to bounded retrieval and a cell commit."""
        self.ws = subject
        scope = workflow_scope(self.run)
        _register, _column, target_ids, err = resolve_requirement_mapping_scope(self.ws, scope)
        if err or not target_ids:
            return DeterministicUnitResult("blocked", (), err or "Invalid gap assessment scope.")
        found = requirement_for_unit(self.ws, unit)
        if found is None:
            return DeterministicUnitResult(
                "skipped", (), "This requirement or its coverage column is no longer in the register."
            )
        register, column, item, index = found
        register_ref = f"requirement_register:{register['id']}"
        task = self.add_task(
            "document_requirements",
            "workflow:document_requirements",
            "Gap assessment",
        )
        basis = requirement_registers.assessment_basis(
            requirement_registers.targets_digest(self.ws, column), item
        )
        state = requirement_registers.cell_state(item, column["id"], basis)
        if state == "auditor" or (
            state == "current" and scope.get("generation_mode") != "force"
        ):
            self.task_detail(
                task,
                f"Requirement {item['id']}: "
                + ("the auditor's answer stands." if state == "auditor" else "already assessed."),
            )
            self.task_status(task, "completed")
            return DeterministicUnitResult("succeeded", (register_ref,))

        requirement = requirement_registers.assessment_requirement(item, index)
        candidates = document_requirements.retrieve_candidates_for_requirement(
            self.ws, requirement, target_ids
        )
        candidates_by_id = {
            str(entry["candidate_id"]): entry
            for entry in candidates
            if str(entry.get("candidate_id") or "")
        }
        known = {str(doc.get("id")): doc for doc in self.ws.documents}
        target_documents = [
            {
                "document_id": tid,
                "title": str(known.get(tid, {}).get("title") or known.get(tid, {}).get("source") or tid),
                "category": str(known.get(tid, {}).get("category") or ""),
            }
            for tid in target_ids
        ]
        source_id = str((register.get("source") or {}).get("document_id") or "")
        source_document = (
            {
                "document_id": source_id,
                "title": str(known[source_id].get("title") or known[source_id].get("source") or source_id),
                "category": str(known[source_id].get("category") or ""),
            }
            if source_id in known
            else {
                "document_id": "",
                "title": str(register.get("title") or register["id"]),
                "category": "requirement register",
            }
        )
        expected = parent_hashes(self.ws, [document_ref(tid) for tid in target_ids])
        identity = self._requirement_mapping_identity()
        target = DocumentRequirementMappingExecutorTarget(
            workspace=self.ws,
            run_id=self.run["id"],
            register_id=str(register["id"]),
            column_id=str(column["id"]),
            item_id=str(item["id"]),
            basis=basis,
            target_document_ids=tuple(target_ids),
            candidates_by_id=candidates_by_id,
            model=identity["model"],
        )

        def context_provider():
            return resolve_context(
                self,
                self.context_resolver,
                capability,
                unit,
                document_requirement_mapping_scope(
                    source_document,
                    requirement,
                    target_documents,
                    candidates,
                    source_ref=requirement_registers.ref(register["id"], str(item["id"])),
                ),
            )

        def on_committed(_stage, _unit, outcome) -> DeterministicUnitResult:
            self.ws = target.workspace
            output = (outcome.receipt.output if outcome and outcome.receipt else {}) or {}
            verdict = str(output.get("verdict") or "")
            self.task_detail(
                task,
                f"Requirement {item['id']}: "
                + (
                    "the auditor answered it meanwhile; their answer stands."
                    if output.get("status") == "kept"
                    else f"{verdict or 'assessed'}."
                ),
            )
            self.task_status(task, "completed")
            return DeterministicUnitResult("succeeded", (register_ref,))

        return BoundUnitPipeline(
            request=UnitPipelineRequest(
                capability_id=capability.id,
                unit_id=unit["id"],
                worker_id=REQUIREMENT_MAPPING_WORKER_ID,
                executor_id=REQUIREMENT_MAPPING_EXECUTOR_ID,
                unit_input={
                    "kind": unit.get("kind"),
                    "input_sha1": unit.get("input_sha1"),
                    "parent_refs": list(unit.get("parent_refs") or []),
                    "register_id": register["id"],
                    "column_id": column["id"],
                    "item_id": str(item["id"]),
                    "basis": basis,
                    "target_document_ids": target_ids,
                    "requirement_index": index,
                },
                activity={
                    "artifact_refs": [register_ref, *(unit.get("parent_refs") or [])],
                    "document_ids": [*([source_id] if source_id in known else []), *target_ids],
                    "task_id": task["id"],
                },
                expected_revision=self.ws.revision,
                expected_parents=expected,
                capability_definition_hash=workflow.capability_definition_hash(
                    capability
                ),
                approval_kind=None,
                proposal_reference=unit.get("proposal_sidecar"),
                receipt_reference=unit.get("receipt_sidecar"),
                model_profile_hash=identity["model_profile_hash"] or None,
            ),
            context_provider=context_provider,
            context_identity_provider=lambda manifest: self.context_resolver.execution_identity(
                capability, manifest
            ),
            target=target,
            approval_provider=None,
            readiness_provider=None,
            on_committed=on_committed,
        )

    # --------------------------------------------- documents.checklist_scoped
    def _bind_checklist_scope(
        self,
        subject: Workspace,
        run: dict,
        capability: workflow.Capability,
        stage: dict,
        unit: dict,
    ) -> BoundUnitPipeline | DeterministicUnitResult:
        """Bind one batch of a register's requirements to a scope turn."""
        self.ws = subject
        scope = workflow_scope(self.run)
        _register, instruction, err, _pending = resolve_checklist_scope(self.ws, scope)
        if err:
            return DeterministicUnitResult("blocked", (), err)
        found = checklist_batch_for_unit(self.ws, unit)
        if found is None:
            return DeterministicUnitResult(
                "skipped", (), "These requirements are no longer in the register."
            )
        register, batch = found
        register_ref = f"requirement_register:{register['id']}"
        first, last = str(batch[0][1]["id"]), str(batch[-1][1]["id"])
        task = self.add_task(
            "checklist_scope", "workflow:checklist_scope", "Checklist scope"
        )
        target = ChecklistScopeExecutorTarget(
            workspace=self.ws,
            run_id=self.run["id"],
            register_id=str(register["id"]),
            bases={
                str(item["id"]): requirement_registers.scope_basis(item, instruction)
                for _index, item in batch
            },
            instruction=instruction,
        )

        def context_provider():
            return resolve_context(
                self,
                self.context_resolver,
                capability,
                unit,
                checklist_scope_context(register, batch, instruction),
            )

        def on_committed(_stage, _unit, outcome) -> DeterministicUnitResult:
            self.ws = target.workspace
            output = (outcome.receipt.output if outcome and outcome.receipt else {}) or {}
            kept = int(output.get("kept") or 0)
            self.task_detail(
                task,
                f"Requirements {first}–{last}: "
                f"{int(output.get('per_instance') or 0)} checked per instance, "
                f"{int(output.get('entity_wide') or 0)} entity-wide"
                + (f", {kept} set by a person and kept" if kept else "")
                + ".",
            )
            self.task_status(task, "completed")
            return DeterministicUnitResult("succeeded", (register_ref,))

        return BoundUnitPipeline(
            request=UnitPipelineRequest(
                capability_id=capability.id,
                unit_id=unit["id"],
                worker_id=CHECKLIST_SCOPE_WORKER_ID,
                executor_id=CHECKLIST_SCOPE_EXECUTOR_ID,
                unit_input={
                    "kind": unit.get("kind"),
                    "input_sha1": unit.get("input_sha1"),
                    "parent_refs": list(unit.get("parent_refs") or []),
                    "register_id": register["id"],
                    # The bases name each requirement as worded and the
                    # instruction, so a proposal for other wording is not reused.
                    "bases": dict(target.bases),
                },
                activity={
                    "artifact_refs": [register_ref],
                    "task_id": task["id"],
                },
                expected_revision=self.ws.revision,
                expected_parents=parent_hashes(self.ws, [register_ref]),
                capability_definition_hash=workflow.capability_definition_hash(capability),
                approval_kind=None,
                proposal_reference=unit.get("proposal_sidecar"),
                receipt_reference=unit.get("receipt_sidecar"),
                model_profile_hash=str(
                    ((self.run.get("model_profiles") or {}).get("text") or {}).get("profile_hash")
                    or ""
                ) or None,
            ),
            context_provider=context_provider,
            context_identity_provider=lambda manifest: self.context_resolver.execution_identity(
                capability, manifest
            ),
            target=target,
            approval_provider=None,
            readiness_provider=None,
            on_committed=on_committed,
        )

    def _checklist_summary(self, subject: Workspace, failed: int) -> str:
        """What a checklist run left: the register, what a reviewer is asked
        per instance and what was left out, or why there is none. A
        document-analysis summary said nothing about either, and a blocked
        request read as a completed one."""
        register, instruction, error, pending = resolve_checklist_scope(
            subject, workflow_scope(self.run)
        )
        if error or register is None:
            return narration.summary_markdown(
                "Checklist", [], f"No checklist was scoped: {error or pending}."
            )
        held = requirement_registers.scope_summary(register)
        owed = requirement_registers.items_to_scope(register, instruction)
        left_out = list(held.get("entity_wide") or [])
        return narration.summary_markdown(
            "Checklist",
            [
                ("Register", register.get("title")),
                ("Requirements checked per instance", held.get("per_instance")),
                ("Requirements left out as entity-wide", len(left_out)),
                ("Left out", [entry["item_id"] for entry in left_out]),
                ("Requirements not yet scoped", len(owed)),
                ("Failed or conflicting batches", failed),
            ],
            "The register keeps every requirement: its Review scope column says "
            "which are asked per instance, each with its question, and why the "
            "rest were left out. A person may change any of them.",
        )

    # ---------------------------------------------------------------- finish
    def _finish_projection(
        self,
        subject: Workspace,
        _workflow_state: dict,
        stages: tuple[dict, ...],
    ) -> FinishProjection:
        """Close the run on real document outcomes, not on unit bookkeeping."""

        self.ws = subject
        self._warn_transcription_omissions()
        self._warn_uncategorized_textless()
        document_scope = self.scope()
        units = [unit for stage in stages for unit in stage.get("units") or []]
        failed = sum(unit.get("status") in {"failed", "conflict"} for unit in units)
        open_units = sum(
            unit.get("status")
            in {"blocked", "awaiting_input", "awaiting_confirmation"}
            for unit in units
        )
        has_reading = (
            has_usable_analysis if subject.kind == AUDIT_PLAN_WORKSPACE_KIND else has_generated_analysis
        )
        analyzed = [
            document_id
            for document_id in document_scope.document_ids
            if has_reading(subject, document_id)
        ]
        next_outcomes = list(unsettled_capabilities(stages))
        self.run["workflow"]["workspace_revision"] = subject.revision
        for document_id in document_scope.document_ids:
            # No document may be left claiming an analysis is in flight once the
            # run is terminal. Only a document still marked in flight is written,
            # so a terminal run does not churn every index it merely read.
            state = str(
                document_analysis.load_index(subject, document_id).get("run_state") or ""
            )
            if state in {"queued", "analyzing"}:
                document_analysis.set_run_state(
                    subject, document_id, "failed" if failed else "idle"
                )
        # Category can be established during this very run. Report evidence
        # excluded by the prose pass even if no reduction unit was expanded.
        skipped_evidence = 0
        if subject.kind == AUDIT_PLAN_WORKSPACE_KIND:
            skipped_evidence = sum(
                document_classification.category(subject, doc_id) in intake.EVIDENCE_DOCUMENT_CATEGORIES
                for doc_id in document_scope.document_ids
            )
        terminal = fold_terminal_status(stages, complete=not skipped_evidence)
        if failed:
            self.run["error"] = first_unit_error(
                stages, "One or more document units failed."
            )
        summary = narration.summary_markdown(
            "Document analysis",
            [
                ("Documents in scope", len(document_scope.document_ids)),
                ("Generated analyses", len(analyzed)),
                ("Failed or conflicting units", failed),
                ("Open workflow units", open_units),
            ],
            ("Review the planning implications. Risk assessments remain unchanged."
             if subject.kind == AUDIT_PLAN_WORKSPACE_KIND else
             "Generated content is awaiting auditor review and is not evidence that controls operated."),
        )
        if skipped_evidence:
            message = (
                f"Skipped {counted(skipped_evidence, 'transaction evidence document')}. "
                "Transaction evidence is analysed in audit engagements. "
                "Check the document category if it was assigned incorrectly."
            )
            self._warn_once(message)
            summary += f"\n\n{message}"
        requested = set((self.run.get("workflow") or {}).get("requested_outcomes") or [])
        if requested == {"documents.checklist_scoped"}:
            summary = self._checklist_summary(subject, failed)
        return FinishProjection(
            next_outcomes=tuple(dict.fromkeys(next_outcomes)),
            summary_markdown=summary,
            terminal_status=terminal,
        )


# Every edge in this graph is partial. One document with no extractable text,
# one type whose sample could not be read, or one chunk that could not be
# analyzed, must not stop the documents the run can still analyze: each later
# capability re-expands against what the earlier one actually produced.
#
# The map used to say that and list three of the seven edges, which left the
# four upstream ones fully blocking. One failed sample then failed the
# sampling stage, blocked induction, blocked chunking, and blocked every
# analysis in the run — the whole engagement starved by one document.
#
# Under 4b.1 the downgrade that completion once created is gone with the routing
# question behind it: transaction evidence has its own pass and its own
# readiness, so an unschema'd voucher no longer "reaches analysis as prose" —
# there is no shared stage left for it to fall through. What replaces the
# warning is the one edge kept blocking below.
_PARTIAL_DEPENDENCIES = {
    "documents.pages_transcribed": {"documents.text_ready"},
    "documents.outline_ready": {
        "documents.text_ready",
        "documents.pages_transcribed",
    },
    "documents.categorized": {"documents.pages_transcribed"},
    "documents.segmented": {"documents.pages_transcribed", "documents.categorized"},
    "documents.types_classified": {"documents.segmented"},
    "documents.evidence_read": {"documents.types_classified"},
    # Partial, and the guarantee it used to carry moved to where it belongs. A
    # master built from eight of eighteen documents is not the type's
    # vocabulary, and stamping it would write a ``schema_version`` claiming
    # otherwise — but expressing that as a *stage* edge made it a claim about
    # the whole corpus. Measured: one bank statement failed on a dangling
    # citation and blocked every stamp in the engagement, including two types
    # whose documents had all read cleanly and agreed with each other.
    #
    # ``_types_awaiting_stamp`` now asks the question per type, which is where
    # the plan puts it: a type with an unread document is not offered for
    # stamping, keeps its ``master_ref`` readings, and is reported — and a type
    # that read cleanly is stamped whatever happened to its neighbours.
    "documents.schemas_stamped": {"documents.evidence_read"},
    "documents.analysis_chunks_ready": {
        "documents.text_ready",
        "documents.pages_transcribed",
        "documents.outline_ready",
        "documents.categorized",
    },
    "documents.analysis_groups_merged": {"documents.analysis_chunks_ready"},
    "documents.analysis_generated": {"documents.analysis_groups_merged"},
    "documents.analysis_reviewed": {"documents.analysis_generated"},
    "documents.requirements_registered": {"documents.analysis_chunks_ready"},
    "documents.requirements_mapped": {"documents.requirements_registered"},
    # Partial like the gap assessment's edge: a register stage one could not
    # make is reported by this stage's own readiness, which names it.
    "documents.checklist_scoped": {"documents.requirements_registered"},
}

_PIPELINE_BINDERS = {
    "documents.pages_transcribed": (
        "_bind_transcription",
        {"worker": TRANSCRIBE_WORKER_ID, "executor": TRANSCRIPT_EXECUTOR_ID},
    ),
    "documents.evidence_read": (
        "_bind_evidence_read",
        {"worker": READ_WORKER_ID, "executor": "documents.read"},
    ),
    "documents.schemas_stamped": (
        "_bind_schema_stamp",
        {"worker": None, "executor": "documents.stamp"},
    ),
    "documents.categorized": (
        "_bind_category",
        {"worker": CATEGORY_WORKER_ID, "executor": "documents.category"},
    ),
    "documents.segmented": (
        "_bind_segment",
        {"worker": SEGMENT_WORKER_ID, "executor": SEGMENT_EXECUTOR_ID},
    ),
    "documents.types_classified": (
        "_bind_classification",
        {"worker": CLASSIFY_WORKER_ID, "executor": "documents.classification"},
    ),
    "documents.analysis_chunks_ready": (
        "_bind_chunk",
        {
            "workers_by_unit_kind": {
                **_TEXT_MAP_WORKERS,
                "document_visual_page_analysis": VISUAL_WORKER_ID,
            },
            "executor": SECTION_NOTE_EXECUTOR_ID,
        },
    ),
    "documents.analysis_groups_merged": (
        "_bind_group",
        {"worker": GROUP_MERGE_WORKER_ID, "executor": None},
    ),
    "documents.analysis_generated": (
        "_bind_reduction",
        {"worker": REDUCTION_WORKER_ID, "executor": "documents.analysis"},
    ),
    "documents.requirements_mapped": (
        "_bind_requirement_mapping",
        {
            "worker": REQUIREMENT_MAPPING_WORKER_ID,
            "executor": REQUIREMENT_MAPPING_EXECUTOR_ID,
        },
    ),
    "documents.checklist_scoped": (
        "_bind_checklist_scope",
        {
            "worker": CHECKLIST_SCOPE_WORKER_ID,
            "executor": CHECKLIST_SCOPE_EXECUTOR_ID,
        },
    ),
}
_DETERMINISTIC_BINDERS = {
    "documents.text_ready": ("_bind_extraction", {"deterministic": "documents.extract"}),
    "documents.outline_ready": ("_bind_outline", {"deterministic": "documents.outline"}),
    "documents.analysis_reviewed": (
        "_bind_review",
        {"deterministic": "documents.review"},
    ),
    "documents.requirements_registered": (
        "_bind_requirement_register",
        {"deterministic": "documents.requirement_register"},
    ),
}


def build_document_capability_executions(
    adapter: DocumentWorkflowExecution,
    capabilities,
    executions: CapabilityExecutionRegistry | None = None,
) -> CapabilityExecutionRegistry:
    """Register one execution binding per supplied document capability.

    Shared with the audit composition, which declares the same three generation
    capabilities and no auditor-review outcome, so both graphs run one document
    implementation rather than two that could drift.
    """
    executions = executions or CapabilityExecutionRegistry()
    for capability in capabilities:
        pipeline_binding = _PIPELINE_BINDERS.get(capability.id)
        if pipeline_binding is not None:
            binder, identity = pipeline_binding
            if adapter.reading_workers and binder in {"_bind_chunk", "_bind_group", "_bind_reduction"}:
                identity = {
                    **identity,
                    "reading_profile": document_analysis.reading_profile(adapter.ws),
                    "reading_profile_version": document_analysis.prompt_version(adapter.ws),
                }
            executions.register(
                CapabilityExecution(
                    capability_id=capability.id,
                    implementation_hash=workflow.canonical_sha256(
                        {"capability": capability.id, **identity}
                    ),
                    pipeline_binder=getattr(adapter, binder),
                )
            )
            continue
        binder, identity = _DETERMINISTIC_BINDERS[capability.id]
        executions.register(
            CapabilityExecution(
                capability_id=capability.id,
                implementation_hash=workflow.canonical_sha256(
                    {"capability": capability.id, **identity}
                ),
                deterministic_executor=getattr(adapter, binder),
            )
        )
    return executions


def build_documents_workflow_runner(
    workspace: Workspace,
    run: dict,
    handle,
    *,
    runtime: RunRuntime | None = None,
    context_resolver: ContextResolver | None = None,
) -> WorkflowRunner:
    """Compose the domain-neutral scheduler with the document bindings."""

    adapter = DocumentWorkflowExecution(
        workspace,
        run,
        handle,
        runtime=runtime,
        context_resolver=context_resolver,
    )
    unit_pipeline = UnitPipeline(
        runtime=adapter.runtime,
        gateway=adapter.model_gateway,
        workers=WORKERS,
        executors=EXECUTORS,
        sidecars=adapter.sidecars,
    )
    adapter.unit_pipeline = unit_pipeline
    executions = build_document_capability_executions(
        adapter, DOCUMENTS_REGISTRY.all()
    )

    checkpoint_handlers = {DOCUMENT_SCOPE_CHECKPOINT: adapter._scope_checkpoint}

    def before_stage(
        subject: Workspace,
        capability: workflow.Capability,
        _stage: dict,
    ) -> None:
        adapter.ws = subject
        checkpoint = STAGE_CHECKPOINTS.get(capability.id)
        if checkpoint is not None:
            checkpoint_handlers[checkpoint]()
        if capability.id == "documents.pages_transcribed":
            adapter._warn_transcription_omissions()
        if capability.id == "documents.categorized":
            adapter._warn_uncategorized_textless()
        if capability.id == "documents.analysis_groups_merged":
            adapter._prepare_group_merge_plan()

    def dependency_policy(
        capability_id: str,
        dependency_id: str,
        _dependency_status: str,
    ) -> bool:
        return dependency_id in _PARTIAL_DEPENDENCIES.get(capability_id, set())

    scheduler = WorkflowRunner(
        subject=workspace,
        run=run,
        runtime=adapter.runtime,
        registry=DOCUMENTS_REGISTRY,
        executions=executions,
        unit_pipeline=unit_pipeline,
        refresh_subject=lambda: refresh_workspace(adapter),
        refresh_limits=lambda _subject: adapter._refresh_dynamic_limits(),
        dependency_policy=dependency_policy,
        before_stage=before_stage,
        stage_checkpoint=stage_checkpoint(adapter),
        milestone_projector=adapter.milestone_projection,
        finish_evaluator=adapter._finish_projection,
    )
    adapter.scheduler = scheduler
    scheduler.execution_adapter = adapter
    return scheduler


__all__ = [
    "DocumentWorkflowExecution",
    "build_document_capability_executions",
    "build_documents_workflow_runner",
]
