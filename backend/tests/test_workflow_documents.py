"""Phase 9 gate: the unified document-analysis workflow.

These tests prove that document extraction, chunk mapping, reduction, and
persistence have exactly one implementation, that it runs on the same
domain-neutral scheduler as the audit and analysis workflows, and that standalone
analysis and the audit-planning dependency reach it through the same capability
declarations.

The invariants that matter most here are billing and durability: a successful
chunk proposal survives a sibling's failure and a restart, a resumed run reuses
it without paying the provider again, and an interrupted persistence commit is
reconciled rather than repeated into a second artifact.
"""

from __future__ import annotations

from io import BytesIO
from types import SimpleNamespace
import json
from pathlib import Path

import pytest
from PIL import Image

from app import (
    cycle_vouching,
    document_analysis,
    document_classification,
    document_context,
    document_schemas,
    document_search,
    documents,
    llm,
    workspaces,
)
from app import document_masters
from app.agent import runner, store, workflow
from app.agent import capabilities as capability_registries
from app.agent.capabilities import documents as document_capabilities
from app.agent.context import PRESETS
from app.agent.documents_execution import (
    DocumentWorkflowExecution,
    build_documents_workflow_runner,
)
from app.agent.executors import EXECUTORS, ExecutorRequest
from app.agent.executors import documents as document_executors
from app.agent.routing import classify_command, resolve_route
from app.agent.workers import WORKERS
from app.agent.workers import documents as document_workers
from app.agent.workflow_dispatch import build_workflow_runner
from app.agent.workflows import audit as audit_workflow
from app.agent.workflows import documents as documents_workflow
from app.workspace_transactions import parent_hashes
from conftest import FakeAgentLLM, wait_run


MAP_TAG = "agent:document_analysis_map"
GROUP_MERGE_TAG = "agent:document_analysis_group_merge"
REDUCE_TAG = "agent:document_analysis_reduce"
VOUCHER_TAG = "agent:document_analysis_voucher"
CLASSIFY_TAG = "agent:document_classification"


def _analysis_calls(fake) -> list[dict]:
    """The document-analysis model calls, with the classification pass removed.

    Every document run now names what the document *is* before mapping it, one
    call per document. These assertions pin the map/reduce sequence, which is a
    separate concern; classification has its own coverage.
    """
    return [call for call in fake.calls if call["tag"] != CLASSIFY_TAG]


def _analysis_tags(fake) -> list[str]:
    return [call["tag"] for call in _analysis_calls(fake)]


def _narrative_markers(analysis: dict) -> set[str]:
    """Every anchor the analysis's prose promises a reader it can open."""

    return document_workers._citation_marker_ids(
        "\n".join(
            (
                str(analysis.get("summary_markdown") or ""),
                str(analysis.get("audit_notes_markdown") or ""),
            )
        )
    )


def _citation_ids(analysis: dict) -> set[str]:
    return {str(item.get("id")) for item in analysis.get("citations") or []}

# Long enough that ``ANALYSIS_CHUNK_CHARACTERS`` splits it into several chunks.
LONG_PAGE = "\n\n".join(
    f"Clause {index}: purchases above the threshold require documented approval "
    "from the finance director before a commitment is made."
    for index in range(1, 900)
)


def _chunk_response(user: str) -> dict:
    source = user.split("RAW SOURCE CHUNK:\n", 1)[-1].strip()
    page = int(user.split("\nPAGE: ", 1)[1].splitlines()[0])
    return {
        "summary_markdown": f"## Summary\n\nApproval is required. [C1]",
        "audit_notes_markdown": "## Notes\n\nObtain evidence of operation. [C1]",
        "citations": [{"id": "C1", "page": page, "excerpt": source[:120].strip()}],
    }


def _first_supplied_citation_id(user: str) -> str:
    if "GENERATED CHUNK ANALYSES:\n" in user:
        raw = user.split("GENERATED CHUNK ANALYSES:\n", 1)[1].split("\n\nYour previous", 1)[0]
        try:
            items = json.loads(raw)
        except json.JSONDecodeError:
            items = []
        for item in items:
            for citation in item.get("citations") or []:
                cid = str(citation.get("id") or "")
                if cid:
                    return cid
    return "ac01-c1"


def _reduce_response(user: str) -> dict:
    cid = _first_supplied_citation_id(user)
    return {
        "summary_markdown": f"## Consolidated summary\n\nApproval is required. [{cid}]",
        "audit_notes_markdown": f"## Consolidated notes\n\nObtain evidence. [{cid}]",
    }


def _fake_model(monkeypatch, overrides: dict | None = None) -> FakeAgentLLM:
    fake = FakeAgentLLM(
        {
            MAP_TAG: _chunk_response,
            GROUP_MERGE_TAG: _reduce_response,
            REDUCE_TAG: _reduce_response,
            **(overrides or {}),
        }
    )
    monkeypatch.setattr(llm, "chat", fake)
    monkeypatch.setattr(
        llm,
        "agent_status",
        lambda: {"configured": True, "provider": "local", "model": "test"},
    )
    return fake


def _document_run(workspace, document_ids, *, action="analyze", mode="auto") -> dict:
    run = store.new_command_run(
        workspace,
        mode,
        {
            "source": "tab_button",
            "text": f"Analyze {len(document_ids)} selected document(s).",
            "goal_template": "document_analysis",
            "requested_outcomes": list(capability_registries.document_analysis_outcomes(workspace.kind)),
            "target_refs": [f"document:{value}" for value in document_ids],
            "generation_mode": "force" if action == "refresh" else "reuse_existing",
        },
        context={"document_ids": list(document_ids), "action": action},
    )
    assert resolve_route(workspace, run) == "workflow"
    return store.load_run(workspace, run["id"])


def _stage(run: dict, capability_id: str) -> dict:
    return next(
        item
        for item in run["workflow"]["stages"]
        if item["capability"] == capability_id
    )


def _drive(workspace, run: dict, capability_id: str):
    """Run one stage through the scheduler exactly as ``execute()`` would."""

    scheduler = build_documents_workflow_runner(
        workspace, run, runner.RunHandle(workspace.id, run["id"])
    )
    scheduler._refresh()
    scheduler._run_stage(_stage(run, capability_id))
    return scheduler


def _policy_workspace(name: str = "Document workflow", *, text: str | None = None):
    ws = workspaces.create_workspace(name)
    document = documents.add_document(
        ws,
        "Procurement Policy.txt",
        (text or "Purchases require documented approval before commitment.").encode(),
        category="policy",
    )
    return ws, document


# --------------------------------------------------------------------------- #
# P9.2 — workflow definition, grouped composition, and routing scope
# --------------------------------------------------------------------------- #
def test_document_graph_declares_a_linear_closure_with_a_stable_hash():
    assert documents_workflow.DEPENDENCIES == {
        "documents.text_ready": (),
        "documents.pages_transcribed": ("documents.text_ready",),
        "documents.outline_ready": (
            "documents.text_ready",
            "documents.pages_transcribed",
        ),
        "documents.categorized": ("documents.pages_transcribed",),
        "documents.segmented": (
            "documents.pages_transcribed",
            "documents.categorized",
        ),
        "documents.types_classified": ("documents.segmented",),
        "documents.evidence_read": ("documents.types_classified",),
        "documents.schemas_stamped": ("documents.evidence_read",),
        "documents.analysis_chunks_ready": (
            "documents.text_ready",
            "documents.pages_transcribed",
            "documents.outline_ready",
            "documents.categorized",
        ),
        "documents.analysis_groups_merged": ("documents.analysis_chunks_ready",),
        "documents.analysis_generated": ("documents.analysis_groups_merged",),
        "documents.analysis_reviewed": ("documents.analysis_generated",),
        "documents.requirements_registered": ("documents.analysis_chunks_ready",),
        "documents.requirements_mapped": ("documents.requirements_registered",),
        "documents.checklist_scoped": ("documents.requirements_registered",),
    }
    assert documents_workflow.FULL_DOCUMENT_OUTCOMES == [
        "documents.outline_ready",
        "documents.categorized",
        "documents.segmented",
        "documents.types_classified",
        "documents.schemas_stamped",
        "documents.analysis_generated",
    ]
    assert documents_workflow.outcomes_for_template("document_analysis") == [
        "documents.outline_ready",
        "documents.categorized",
        "documents.segmented",
        "documents.types_classified",
        "documents.schemas_stamped",
        "documents.analysis_generated",
    ]

    registry = capability_registries.build_documents_registry()
    # The prose closure no longer drags the evidence read behind it. That is the
    # schema edge coming off ``analysis_chunks_ready``: this pass carries
    # planning prose, which needs no vocabulary, and making a policy summary wait
    # on eighteen payment instructions bought nothing. What it does still wait
    # for is page transcription and the category, because scanned PDFs must be
    # readable before categorization and excluding evidence requires knowing
    # which documents are evidence.
    assert registry.closure(["documents.analysis_generated"]) == [
        "documents.text_ready",
        "documents.pages_transcribed",
        "documents.outline_ready",
        "documents.categorized",
        "documents.analysis_chunks_ready",
        "documents.analysis_groups_merged",
        "documents.analysis_generated",
    ]
    assert registry.closure(["documents.schemas_stamped"]) == [
        "documents.text_ready",
        "documents.pages_transcribed",
        "documents.categorized",
        "documents.segmented",
        "documents.types_classified",
        "documents.evidence_read",
        "documents.schemas_stamped",
    ]

    baseline = documents_workflow.definition_hash()
    assert baseline == documents_workflow.definition_hash()
    assert baseline != audit_workflow.definition_hash()


def test_audit_graph_reuses_the_same_document_declarations():
    # The document capabilities are declared once. The audit graph composes the
    # three generation outcomes through a view of the same module, so their
    # edges, readiness, unit expansion, and context cannot drift apart.
    audit_declared = {
        capability.id: capability
        for capability in capability_registries.AUDIT_REGISTRY.all()
    }
    document_declared = {
        capability.id: capability
        for capability in capability_registries.DOCUMENTS_REGISTRY.all()
    }

    for capability_id in documents_workflow.AUDIT_CAPABILITY_IDS:
        audit_capability = audit_declared[capability_id]
        document_capability = document_declared[capability_id]
        assert audit_capability.depends_on == document_capability.depends_on
        assert audit_capability.context == document_capability.context
        assert audit_capability.readiness is document_capability.readiness
        assert audit_capability.expand_units is document_capability.expand_units

    # Auditor review is deliberately absent from the audit graph.
    assert "documents.analysis_reviewed" not in audit_declared
    assert audit_declared["planning.context_ready"].depends_on == (
        "sources.imported",
        "documents.analysis_generated",
    )


def test_document_requests_route_to_the_narrowest_declaring_workflow():
    assert (
        capability_registries.workflow_for_outcomes(["documents.analysis_generated"])
        == documents_workflow.WORKFLOW_ID
    )
    assert (
        capability_registries.workflow_for_outcomes(["planning.apm_ready"])
        == audit_workflow.WORKFLOW_ID
    )

    # A caller that names the outcomes — a tab button, a suggestion, the
    # steering loop — still resolves to the narrowest workflow that declares
    # them, with no model turn.
    resolved = classify_command(
        {
            "source": "tab_button",
            "text": "Analyse these documents",
            "requested_outcomes": [
                "documents.categorized",
                "documents.types_classified",
                "documents.schemas_stamped",
                "documents.analysis_generated",
            ],
        }
    )
    assert resolved["route"] == "workflow"
    assert resolved["workflow_definition"] == documents_workflow.WORKFLOW_ID

    # Since step 7 the same request typed as a sentence is the loop's, which
    # requests those outcomes itself after reading what the workspace holds.
    typed = classify_command({"source": "chat", "text": "analyse these documents"})
    assert typed["route"] == "agent"
    attached = classify_command({"source": "chat", "text": "attach this file to DT-1"})
    assert attached["route"] == "agent"


def test_declared_context_presets_are_registered_and_document_scoped():
    registered = {preset.preset_id for preset in PRESETS.all()}
    assert {"documents.analysis_chunk", "documents.analysis_reduction"} <= registered

    reduction = PRESETS.get("documents.analysis_reduction").spec
    representations = {
        representation.kind
        for source in reduction.sources
        for representation in source.representations
    }
    # The reduction is declared with no raw-source representation at all, so
    # "you receive no raw source" is policy the resolver enforces.
    assert "raw_pages" not in representations
    assert not reduction.privacy.allow_table_rows


# --------------------------------------------------------------------------- #
# P9.3 — deterministic text readiness and extraction
# --------------------------------------------------------------------------- #
def test_unit_expansion_never_extracts_and_readiness_reports_missing_text():
    ws, document = _policy_workspace("Deterministic extraction")
    scope = {"target_refs": [f"document:{document['id']}"]}
    cache = documents.cache_path(ws, document["id"])
    cache.unlink(missing_ok=True)

    registry = capability_registries.build_documents_registry()
    readiness = registry.get("documents.text_ready").readiness(ws, scope)

    assert readiness.state == "missing"
    # Asking what work remains must not perform the work.
    assert not cache.exists()
    assert document_capabilities.chunk_specs(ws, document["id"], scope) == []

    document_executors.extract_text(ws, document["id"])
    refreshed = workspaces.load_workspace(ws.id)

    assert registry.get("documents.text_ready").readiness(refreshed, scope).satisfied
    assert document_capabilities.chunk_specs(refreshed, document["id"], scope)


def _image_only_run(mode: str, monkeypatch):
    ws = workspaces.create_workspace(f"Image only document {mode}")
    document = documents.add_document(ws, "scan.png", b"\x89PNG\r\n\x1a\n" + b"0" * 64)
    fake = _fake_model(monkeypatch)
    monkeypatch.setattr(
        llm,
        "model_profile_snapshot",
        lambda: {
            "text": {
                "name": "text",
                "provider": "local",
                "model": "test",
                "capabilities": [],
                "configuration_source": "test",
                "configured": True,
                "base_url": "http://local.test/v1",
                "profile_hash": f"sha256:{'1' * 64}",
                "unavailability_reason": None,
            },
            "vision": {
                "name": "vision",
                "provider": "local",
                "model": "test-vision",
                "capabilities": [],
                "configuration_source": "test",
                "configured": False,
                "base_url": "http://local.test/v1",
                "profile_hash": f"sha256:{'2' * 64}",
                "unavailability_reason": "No vision profile is configured.",
            },
        },
    )

    finished = wait_run(ws, runner.start_command_run(
        ws,
        mode,
        {
            "source": "tab_button",
            "text": "Analyze 1 selected document(s).",
            "goal_template": "document_analysis",
            "requested_outcomes": list(documents_workflow.FULL_DOCUMENT_OUTCOMES),
            "target_refs": [f"document:{document['id']}"],
        },
        context={"document_ids": [document["id"]], "action": "analyze"},
    )["id"])
    units = [
        unit
        for stage in finished["workflow"]["stages"]
        for unit in stage.get("units") or []
    ]
    return ws, document, finished, units, fake


@pytest.mark.parametrize("mode", ["permission", "auto"])
def test_an_image_only_document_without_vision_is_left_for_review(mode, monkeypatch):
    """Known lack of vision is an explicit, provider-free open item -- in
    either mode. Auto mode has no approval to delegate here: there is nothing
    a run could approve, only a document nobody configured a model to read."""
    ws, document, finished, units, fake = _image_only_run(mode, monkeypatch)

    assert finished["status"] == "completed_with_open_items"
    assert any(
        unit["status"] == "awaiting_confirmation"
        and unit["error"] == document_executors.DOCUMENT_REQUIRES_VISION
        for unit in units
    )
    assert document_analysis.generated_record(
        workspaces.load_workspace(ws.id), document["id"]
    ) is None
    assert fake.calls == []


def test_standalone_png_uses_one_visual_call_and_commits_without_reduction(
    monkeypatch,
):
    output = BytesIO()
    Image.new("RGB", (900, 600), "white").save(output, format="PNG")
    ws = workspaces.create_workspace("Visual document success")
    document = documents.add_document(ws, "org-chart.png", output.getvalue())
    fake = _fake_model(
        monkeypatch,
        {
            "agent:document_analysis_visual_map": {
                "transcription_markdown": (
                    "## Visual transcription\n\nThe chart places Finance under "
                    "the Chief Financial Officer."
                ),
                "summary_markdown": "## Summary\n\nFinance reports to the CFO. [V1]",
                "audit_notes_markdown": (
                    "## Notes\n\nConfirm the reporting relationship with the "
                    "approved organization register. [V1]"
                ),
                "citations": [
                    {
                        "id": "V1",
                        "kind": "visual",
                        "page": 1,
                        "tile_order": 0,
                        "description": "Finance box connected below the CFO box.",
                        "region": {
                            "x": 0.1,
                            "y": 0.1,
                            "width": 0.8,
                            "height": 0.8,
                        },
                    }
                ],
            }
        },
    )
    monkeypatch.setattr(
        llm,
        "model_profile_snapshot",
        lambda: {
            "text": {
                "name": "text",
                "provider": "local",
                "model": "test",
                "capabilities": [],
                "configuration_source": "test",
                "configured": True,
                "base_url": "http://local.test/v1",
                "profile_hash": f"sha256:{'1' * 64}",
                "unavailability_reason": None,
            },
            "vision": {
                "name": "vision",
                "provider": "local",
                "model": "test-vision",
                "capabilities": ["vision"],
                "configuration_source": "test",
                "configured": True,
                "base_url": "http://local.test/v1",
                "profile_hash": f"sha256:{'3' * 64}",
                "unavailability_reason": None,
            },
        },
    )

    finished = wait_run(
        ws,
        runner.start_command_run(
            ws,
            "auto",
            {
                "source": "tab_button",
                "text": "Analyze one visual document.",
                "goal_template": "document_analysis",
                "requested_outcomes": list(
                    documents_workflow.FULL_DOCUMENT_OUTCOMES
                ),
                "target_refs": [f"document:{document['id']}"],
            },
            context={"document_ids": [document["id"]], "action": "analyze"},
        )["id"],
    )

    generated = document_analysis.generated_record(
        workspaces.load_workspace(ws.id), document["id"]
    )
    assert finished["status"] == "completed", (
        finished.get("error"),
        [
            (stage["capability"], unit["status"], unit.get("error"))
            for stage in finished["workflow"]["stages"]
            for unit in stage.get("units") or []
        ],
    )
    assert _analysis_tags(fake) == [
        "agent:document_analysis_visual_map"
    ]
    assert generated is not None
    assert generated["vision_used"] is True
    assert generated["derived_text_markdown"].startswith(
        "## Visual transcription"
    )
    assert generated["citations"][0]["evidence_kind"] == "visual"
    assert generated["generation_profiles"][0]["name"] == "vision"

    reused = wait_run(
        ws,
        runner.start_command_run(
            ws,
            "auto",
            {
                "source": "tab_button",
                "text": "Analyze the same visual document.",
                "goal_template": "document_analysis",
                "requested_outcomes": list(
                    documents_workflow.FULL_DOCUMENT_OUTCOMES
                ),
                "target_refs": [f"document:{document['id']}"],
            },
            context={"document_ids": [document["id"]], "action": "analyze"},
        )["id"],
    )
    context = document_context.get_document_context(
        workspaces.load_workspace(ws.id),
        document["id"],
        "pages",
        record_activity=False,
    )
    assert reused["status"] == "completed"
    assert len(_analysis_calls(fake)) == 1
    assert "AI-derived visual transcription" in context["content"]
    assert "Finance under" in context["content"]


# --------------------------------------------------------------------------- #
# P9.4 / P9.5 — bounded, stably ordered chunk fan-out with per-chunk proposals
# --------------------------------------------------------------------------- #
def test_multi_chunk_fan_out_is_bounded_and_stably_ordered(monkeypatch):
    ws, document = _policy_workspace("Chunk fan-out", text=LONG_PAGE)
    documents.extract_document(ws, document["id"])
    fake = _fake_model(monkeypatch)
    run = _document_run(ws, [document["id"]])

    scheduler = _drive(ws, run, "documents.analysis_chunks_ready")
    stage = _stage(run, "documents.analysis_chunks_ready")

    assert len(stage["units"]) > 1
    assert all(unit["status"] == "succeeded" for unit in stage["units"])
    # Concurrency is bounded by the run's declared model concurrency, and the
    # durable unit order stays in deterministic document source order regardless
    # of parallel completion timing.
    expected_ids = [
        workflow.semantic_unit_id(
            "document_chunk", document["id"], spec["unit_key"]
        )
        for spec in document_capabilities.chunk_specs(
            workspaces.load_workspace(ws.id),
            document["id"],
            {"document_ids": [document["id"]]},
        )
    ]
    assert [unit["id"] for unit in stage["units"]] == expected_ids
    assert len([call for call in fake.calls if call["tag"] == MAP_TAG]) == len(
        stage["units"]
    )
    # Every text section unit persisted its proposal AND committed a durable
    # section note under Documents/.analysis/<id>/sections/.
    for unit in stage["units"]:
        payload = scheduler.execution_adapter.sidecars.load_proposal(unit["id"])
        assert payload["proposal"]["chunk_id"]
        assert payload["proposal"]["citations"]
        assert unit["receipt_sidecar"] is not None
        unit_sha = payload["proposal"]["unit_text_sha"]
        assert document_analysis.section_note_path(
            workspaces.load_workspace(ws.id), document["id"], unit_sha
        ).exists()


def test_text_chunk_worker_returns_freeform_markdown_without_a_tool_call(monkeypatch):
    ws, document = _policy_workspace("Freeform document Markdown")
    documents.extract_document(ws, document["id"])
    fake = _fake_model(monkeypatch)
    run = _document_run(ws, [document["id"]])

    _drive(ws, run, "documents.analysis_chunks_ready")

    call = next(item for item in fake.calls if item["tag"] == MAP_TAG)
    assert call["tool_choice"] is None
    assert call["tools"] is None
    assert "freeform Markdown string" in call["messages"][0]["content"]


def test_text_chunk_accepts_the_legacy_exact_excerpt_alias_after_exact_validation(monkeypatch):
    ws, document = _policy_workspace("Exact excerpt compatibility")
    documents.extract_document(ws, document["id"])

    def legacy_response(user: str) -> dict:
        response = _chunk_response(user)
        response["citations"][0]["exact_excerpt"] = response["citations"][0].pop("excerpt")
        return response

    _fake_model(monkeypatch, {MAP_TAG: legacy_response})
    run = _document_run(ws, [document["id"]])

    _drive(ws, run, "documents.analysis_chunks_ready")

    unit = _stage(run, "documents.analysis_chunks_ready")["units"][0]
    assert unit["status"] == "succeeded"
    proposal = json.loads(
        (
            Path(ws.root)
            / "AgentRuns"
            / run["id"]
            / unit["proposal_sidecar"]["path"]
        ).read_text(encoding="utf-8")
    )
    assert proposal["proposal"]["citations"][0]["excerpt"]


def test_a_marker_whose_excerpt_did_not_survive_never_reaches_the_analysis(
    monkeypatch,
):
    """The prose cites exactly the citations the generated analysis carries.

    ``validate_citations`` drops an excerpt that is not verbatim in the chunk,
    and the marker naming it used to stay in the prose regardless: nine of
    sixteen markers in one expenses analysis named no record. Nothing reports
    that — ``executors.planning._resolved_criteria_refs`` skips a citation id it
    cannot resolve without a word — so an RCM row resting on one of those
    markers lost its criterion silently at commit.
    """

    ws, document = _policy_workspace("Unbound marker")
    documents.extract_document(ws, document["id"])

    def paraphrasing(user: str) -> dict:
        source = _source_of(user)
        page = int(user.split("\nPAGE: ", 1)[1].splitlines()[0])
        return {
            "summary_markdown": (
                "## Summary\n\nApproval is required [C1], before a commitment "
                "is made [C2]."
            ),
            "audit_notes_markdown": (
                "## Notes\n\nObtain evidence of operation [C2]."
            ),
            "citations": [
                {"id": "C1", "page": page, "excerpt": source[:20].strip()},
                # A paraphrase of the same sentence: close enough to read as
                # evidence, absent from the source, and dropped for being so.
                {"id": "C2", "page": page, "excerpt": "approval is needed first"},
            ],
        }

    fake = _fake_model(monkeypatch, {MAP_TAG: paraphrasing})
    run = _document_run(ws, [document["id"]])

    _drive(ws, run, "documents.analysis_chunks_ready")
    _drive(ws, run, "documents.analysis_generated")

    # The repair turn asked for the excerpt back; this model paraphrased again.
    assert len([call for call in fake.calls if call["tag"] == MAP_TAG]) == 2

    generated = document_analysis.load_analysis(
        workspaces.load_workspace(ws.id), document["id"]
    )["generated"]
    assert _narrative_markers(generated) == _citation_ids(generated) == {"ac01-c1"}
    # The statement survives; only the anchor it could not honour is gone.
    assert "[C2]" not in generated["summary_markdown"]
    assert "[ac01-c2]" not in generated["summary_markdown"]
    assert "before a commitment is made." in generated["summary_markdown"]


def test_a_repaired_excerpt_keeps_its_citation_instead_of_losing_the_marker(
    monkeypatch,
):
    """Stripping is the fallback. The repair turn is the answer that is tried."""

    ws, document = _policy_workspace("Repaired excerpt")
    documents.extract_document(ws, document["id"])
    attempts = {"count": 0}

    def paraphrase_then_copy(user: str) -> dict:
        attempts["count"] += 1
        source = _source_of(user)
        page = int(user.split("\nPAGE: ", 1)[1].splitlines()[0])
        return {
            "summary_markdown": (
                "## Summary\n\nApproval is required [C1] before commitment [C2]."
            ),
            "audit_notes_markdown": "## Notes\n\nObtain evidence [C2].",
            "citations": [
                {"id": "C1", "page": page, "excerpt": source[:20].strip()},
                {
                    "id": "C2",
                    "page": page,
                    "excerpt": (
                        source[-24:].strip()
                        if attempts["count"] > 1
                        else "approval is needed first"
                    ),
                },
            ],
        }

    _fake_model(monkeypatch, {MAP_TAG: paraphrase_then_copy})
    run = _document_run(ws, [document["id"]])

    _drive(ws, run, "documents.analysis_chunks_ready")
    _drive(ws, run, "documents.analysis_generated")

    generated = document_analysis.load_analysis(
        workspaces.load_workspace(ws.id), document["id"]
    )["generated"]
    assert _narrative_markers(generated) == _citation_ids(generated) == {"ac01-c1", "ac01-c2"}
    assert "[ac01-c2]" in generated["summary_markdown"]


def test_one_failed_chunk_keeps_its_siblings_proposals(monkeypatch):
    ws, document = _policy_workspace("Chunk failure isolation", text=LONG_PAGE)
    documents.extract_document(ws, document["id"])
    calls = {"count": 0}

    def flaky(user: str) -> dict:
        calls["count"] += 1
        if calls["count"] == 2:
            raise llm.LLMError("the provider dropped this chunk")
        return _chunk_response(user)

    _fake_model(monkeypatch, {MAP_TAG: flaky})
    run = _document_run(ws, [document["id"]])
    scheduler = _drive(ws, run, "documents.analysis_chunks_ready")
    stage = _stage(run, "documents.analysis_chunks_ready")

    statuses = [unit["status"] for unit in stage["units"]]
    assert statuses.count("failed") == 1
    assert statuses.count("succeeded") == len(statuses) - 1
    # All-settled: the successful siblings kept the proposals they paid for.
    for unit in stage["units"]:
        payload = scheduler.execution_adapter.sidecars.load_proposal(unit["id"])
        if unit["status"] == "succeeded":
            assert payload["proposal"]["summary_markdown"]
        else:
            assert payload is None


def test_resume_reuses_chunk_proposals_without_rebilling(monkeypatch):
    ws, document = _policy_workspace("Chunk proposal reuse", text=LONG_PAGE)
    documents.extract_document(ws, document["id"])
    fake = _fake_model(monkeypatch)
    run = _document_run(ws, [document["id"]])

    _drive(ws, run, "documents.analysis_chunks_ready")
    first = len([call for call in fake.calls if call["tag"] == MAP_TAG])
    assert first > 1

    # Re-open the interrupted stage and drive it again: the persisted proposals
    # still carry a compatible execution identity, so no provider call repeats.
    stage = _stage(run, "documents.analysis_chunks_ready")
    for unit in stage["units"]:
        unit["status"] = "queued"
        unit["attempts"] = 0
        unit["finished_at"] = None
    stage["status"] = "queued"
    store.save_run(ws, run)

    reloaded = store.load_run(ws, run["id"])
    _drive(ws, reloaded, "documents.analysis_chunks_ready")

    assert len([call for call in fake.calls if call["tag"] == MAP_TAG]) == first
    assert all(
        unit["status"] == "succeeded"
        for unit in _stage(reloaded, "documents.analysis_chunks_ready")["units"]
    )


# --------------------------------------------------------------------------- #
# P9.6 — one reduction worker over persisted chunk proposals
# --------------------------------------------------------------------------- #
def test_reduction_consumes_only_chunk_proposals_and_carries_their_citations(
    monkeypatch,
):
    ws, document = _policy_workspace("Reduction inputs", text=LONG_PAGE)
    documents.extract_document(ws, document["id"])
    fake = _fake_model(monkeypatch)
    run = _document_run(ws, [document["id"]])

    _drive(ws, run, "documents.analysis_chunks_ready")
    _drive(ws, run, "documents.analysis_generated")

    reduce_calls = [call for call in fake.calls if call["tag"] == REDUCE_TAG]
    assert len(reduce_calls) == 1
    supplied = reduce_calls[0]["messages"][-1]["content"]
    assert "GENERATED CHUNK ANALYSES" in supplied
    # The reduction never sees raw source.
    assert "RAW SOURCE CHUNK" not in supplied
    chunk_ids = [
        item["chunk_id"]
        for item in json.loads(supplied.split("GENERATED CHUNK ANALYSES:\n", 1)[1])
    ]
    assert chunk_ids == sorted(chunk_ids)

    analysis = document_analysis.load_analysis(
        workspaces.load_workspace(ws.id), document["id"]
    )
    assert analysis["generated"]["summary_markdown"].startswith("## Consolidated")
    # Citations came from the map worker's supplied chunks, not from the
    # reduction, which saw no text to cite.
    assert analysis["generated"]["citations"]
    assert all(item["excerpt_hash"] for item in analysis["generated"]["citations"])
    generated = analysis["generated"]
    assert _narrative_markers(generated) <= _citation_ids(generated)


def test_the_reduction_cannot_cite_an_id_its_chunk_analyses_never_bound(
    monkeypatch,
):
    """A consolidation sees no source, so it can invent nothing to cite either.

    It is told to preserve the markers it was given, and preserving them is
    exactly where a renumbered or carried-over id appears — in prose that no
    longer travels with the chunk whose citations would have anchored it.
    """

    ws, document = _policy_workspace("Reduction marker", text=LONG_PAGE)
    documents.extract_document(ws, document["id"])

    def inventive(_user: str) -> dict:
        return {
            "summary_markdown": (
                "## Consolidated summary\n\nApproval is required [ac01-c1] for "
                "every purchase [C9]."
            ),
            "audit_notes_markdown": "## Consolidated notes\n\nObtain evidence [ac01-c1].",
        }

    fake = _fake_model(monkeypatch, {REDUCE_TAG: inventive})
    run = _document_run(ws, [document["id"]])

    _drive(ws, run, "documents.analysis_chunks_ready")
    _drive(ws, run, "documents.analysis_generated")

    assert len([call for call in fake.calls if call["tag"] == REDUCE_TAG]) == 2

    generated = document_analysis.load_analysis(
        workspaces.load_workspace(ws.id), document["id"]
    )["generated"]
    assert _narrative_markers(generated) == {"ac01-c1"}
    assert _narrative_markers(generated) <= _citation_ids(generated)
    assert "[C9]" not in generated["summary_markdown"]
    assert "for every purchase." in generated["summary_markdown"]


def test_a_single_chunk_document_commits_without_a_reduction_turn(monkeypatch):
    ws, document = _policy_workspace("Single chunk document")
    documents.extract_document(ws, document["id"])
    fake = _fake_model(monkeypatch)
    run = _document_run(ws, [document["id"]])

    _drive(ws, run, "documents.analysis_chunks_ready")
    _drive(ws, run, "documents.analysis_generated")

    # Consolidating one chunk analysis is the identity, so no provider turn is
    # spent on it — but the commit still produced a durable receipt.
    assert _analysis_tags(fake) == [MAP_TAG]
    unit = _stage(run, "documents.analysis_generated")["units"][0]
    assert unit["status"] == "succeeded"
    assert unit["receipt_sidecar"]["receipt_hash"]
    reading = document_analysis.generated_record(ws.reload(), document["id"])
    assert reading["reading_profile"] == "audit_engagement"
    assert "planning_reading" not in reading
    assert reading["prompt_version"] == document_analysis.ANALYSIS_PROMPT_VERSION
    assert reading["audit_notes_markdown"].startswith("## Notes")


# --------------------------------------------------------------------------- #
# P9.7 — one persistence executor with CAS, receipts, and reconciliation
# --------------------------------------------------------------------------- #
def test_persistence_reconciles_an_interrupted_commit_instead_of_repeating_it(
    monkeypatch,
):
    ws, document = _policy_workspace("Interrupted persistence")
    extracted = documents.extract_document(ws, document["id"])
    _fake_model(monkeypatch)
    run = _document_run(ws, [document["id"]])
    _drive(ws, run, "documents.analysis_chunks_ready")
    _drive(ws, run, "documents.analysis_generated")

    fresh = workspaces.load_workspace(ws.id)
    committed = document_analysis.generated_record(fresh, document["id"])
    unit = _stage(run, "documents.analysis_generated")["units"][0]
    proposal = {
        "summary_markdown": committed["summary_markdown"],
        "audit_notes_markdown": committed["audit_notes_markdown"],
        "citations": committed["citations"],
        "coverage": committed["coverage"],
    }
    parent_ref = document_executors.document_ref(document["id"])
    request = ExecutorRequest(
        executor_id=document_executors.ANALYSIS_EXECUTOR_ID,
        capability_id="documents.analysis_generated",
        unit_id=unit["id"],
        proposal=proposal,
        expected_revision=fresh.revision - 1,
        expected_parents=parent_hashes(fresh, [parent_ref]),
        activity={},
    )
    target = document_executors.DocumentAnalysisExecutorTarget(
        fresh, run["id"], document["id"], extracted=extracted
    )

    reconciliation = EXECUTORS.reconcile(request, target)

    assert reconciliation.disposition == "already_applied"
    assert reconciliation.result.artifact_refs == (
        document_executors.analysis_ref(document["id"]),
    )
    # A second commit for the same unit never runs, so no duplicate artifact.
    generated = Path(fresh.root) / "Documents" / ".analysis" / document["id"] / "generated"
    assert len(list(generated.glob("*.json"))) == 1


def test_a_replaced_source_document_is_a_conflict_not_an_overwrite(monkeypatch):
    ws, document = _policy_workspace("Replaced source")
    extracted = documents.extract_document(ws, document["id"])
    _fake_model(monkeypatch)
    run = _document_run(ws, [document["id"]])

    stale_parents = parent_hashes(
        ws, [document_executors.document_ref(document["id"])]
    )
    documents.replace_document(
        ws, document["id"], "Procurement Policy.txt", b"A completely different policy."
    )
    fresh = workspaces.load_workspace(ws.id)

    request = ExecutorRequest(
        executor_id=document_executors.ANALYSIS_EXECUTOR_ID,
        capability_id="documents.analysis_generated",
        unit_id="document_analysis:x",
        proposal={
            "summary_markdown": "Summary.",
            "audit_notes_markdown": "Notes.",
            "citations": [],
            "coverage": {"state": "complete", "analyzed_pages": [1], "omitted_pages": []},
        },
        expected_revision=fresh.revision,
        expected_parents=stale_parents,
        activity={},
    )
    target = document_executors.DocumentAnalysisExecutorTarget(
        fresh, run["id"], document["id"], extracted=extracted
    )

    assert EXECUTORS.reconcile(request, target).disposition == "conflict"


def test_explicit_force_resolves_current_content_as_a_review_candidate(monkeypatch):
    ws, document = _policy_workspace("Explicit regeneration")
    documents.extract_document(ws, document["id"])
    _fake_model(monkeypatch)

    first = wait_run(ws, runner.start_command_run(
        ws,
        "auto",
        {
            "source": "tab_button",
            "text": "Analyze 1 selected document(s).",
            "goal_template": "document_analysis",
            "requested_outcomes": list(documents_workflow.FULL_DOCUMENT_OUTCOMES),
            "target_refs": [f"document:{document['id']}"],
        },
        context={"document_ids": [document["id"]], "action": "analyze"},
    )["id"])
    assert first["status"] == "completed"
    active = document_analysis.load_index(
        workspaces.load_workspace(ws.id), document["id"]
    )["active_analysis_id"]

    second = wait_run(ws, runner.start_command_run(
        ws,
        "auto",
        {
            "source": "tab_button",
            "text": "Analyze 1 selected document(s).",
            "goal_template": "document_analysis",
            "requested_outcomes": list(documents_workflow.FULL_DOCUMENT_OUTCOMES),
            "target_refs": [f"document:{document['id']}"],
            "generation_mode": "force",
        },
        context={"document_ids": [document["id"]], "action": "refresh"},
    )["id"])
    assert second["status"] == "completed"

    reloaded = workspaces.load_workspace(ws.id)
    index = document_analysis.load_index(reloaded, document["id"])
    # An explicit regeneration lands as a candidate the auditor accepts; it never
    # silently replaces the active artifact.
    assert index["active_analysis_id"] == active
    assert index["candidate_analysis_id"] not in (None, active)


def test_reuse_does_not_assess_currency(monkeypatch):
    ws, document = _policy_workspace("Reuse without currency")
    documents.extract_document(ws, document["id"])
    fake = _fake_model(monkeypatch)

    for _ in range(2):
        finished = wait_run(ws, runner.start_command_run(
            ws,
            "auto",
            {
                "source": "tab_button",
                "text": "Analyze 1 selected document(s).",
                "goal_template": "document_analysis",
                "requested_outcomes": list(documents_workflow.FULL_DOCUMENT_OUTCOMES),
                "target_refs": [f"document:{document['id']}"],
            },
            context={"document_ids": [document["id"]], "action": "analyze"},
        )["id"])
        assert finished["status"] == "completed"

    # The second run reused the existing outcome without a provider call and
    # without asking whether it is still current.
    assert len([call for call in fake.calls if call["tag"] == MAP_TAG]) == 1
    assert finished["workflow"]["reused_capabilities"] == [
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
    ]
    assert all(
        detail["currency_status"] == "not_assessed"
        for detail in finished["workflow"]["reused_capability_details"]
    )


# --------------------------------------------------------------------------- #
# P9.8 — generated and reviewed are separate outcomes
# --------------------------------------------------------------------------- #
def test_generated_is_never_treated_as_reviewed(monkeypatch):
    ws, document = _policy_workspace("Review separation")
    documents.extract_document(ws, document["id"])
    _fake_model(monkeypatch)

    finished = wait_run(ws, runner.start_command_run(
        ws,
        "auto",
        {
            "source": "chat",
            "text": "Review these documents.",
            "requested_outcomes": ["documents.analysis_reviewed"],
            "target_refs": [f"document:{document['id']}"],
        },
    )["id"])
    reloaded = workspaces.load_workspace(ws.id)
    analysis = document_analysis.load_analysis(reloaded, document["id"])

    # The analysis exists, the run is open, and nothing the agent did marked it
    # reviewed.
    assert analysis["generated"]
    assert analysis["review"]["review_state"] == "needs_review"
    assert finished["status"] == "completed_with_open_items"
    review_unit = _stage(finished, "documents.analysis_reviewed")["units"][0]
    assert review_unit["status"] == "awaiting_confirmation"
    assert review_unit["error"] == document_executors.DOCUMENT_REVIEW_REQUIRED

    # Only the auditor's own decision satisfies the outcome.
    document_analysis.patch_review(
        reloaded,
        document["id"],
        {"review_revision": analysis["review_revision"], "review_state": "reviewed"},
    )
    registry = capability_registries.build_documents_registry()
    assert registry.get("documents.analysis_reviewed").readiness(
        workspaces.load_workspace(ws.id),
        {"target_refs": [f"document:{document['id']}"]},
    ).satisfied


def test_status_projection_survives_the_workflow(monkeypatch):
    ws, document = _policy_workspace("Status projection")
    documents.extract_document(ws, document["id"])
    _fake_model(monkeypatch)

    wait_run(ws, runner.start_command_run(
        ws,
        "auto",
        {
            "source": "tab_button",
            "text": "Analyze 1 selected document(s).",
            "goal_template": "document_analysis",
            "requested_outcomes": list(documents_workflow.FULL_DOCUMENT_OUTCOMES),
            "target_refs": [f"document:{document['id']}"],
        },
        context={"document_ids": [document["id"]], "action": "analyze"},
    )["id"])

    reloaded = workspaces.load_workspace(ws.id)
    entry = next(
        item
        for item in document_analysis.inventory(reloaded)
        if item["id"] == document["id"]
    )

    assert entry["analysis_run_state"] == "idle"
    assert entry["analysis_coverage_state"] == "complete"
    assert entry["analysis_validity_state"] == "current"
    assert entry["analysis_review_state"] == "needs_review"
    # The workflow does not leave a document claiming a resumable leaf run.
    assert entry["analysis_resumable_run_id"] is None


# --------------------------------------------------------------------------- #
# P9.9 / P9.10 — one implementation for both callers
# --------------------------------------------------------------------------- #
def test_standalone_and_planning_use_the_same_workers_and_executor():
    workers = {definition.worker_id for definition in WORKERS.all()}
    executors = {definition.executor_id for definition in EXECUTORS.all()}

    # One text map worker, one visual map worker, one reduction worker, and one
    # persistence executor are shared by standalone and audit callers. The map
    # carries planning prose; everything downstream of it — reduction,
    # persistence, reconciliation — is the single shared implementation.
    #
    # Two sit *before* it and say what a document is: the category says whether
    # this engagement holds it as transaction evidence, the type says what it is.
    # Both have to answer, and only one of them was once being asked.
    #
    # ``documents.evidence_read`` is the one that replaced a family. It reads a
    # whole evidence document — text and page images in one call — against its
    # type's accumulating master, and there is no sample worker and no
    # reconciliation, because there is no guess left to police.
    assert {
        "documents.page_transcription",
        "documents.analysis_chunk",
        "documents.analysis_visual_page",
        "documents.analysis_group_merge",
        "documents.analysis_reduction",
        "documents.category",
        "documents.segment_pack",
        "documents.classification",
        "documents.evidence_read",
        "documents.analysis_structured",
        "documents.requirement_mapping",
        "documents.checklist_scope",
    } <= workers
    assert len({name for name in workers if name.startswith("documents.")}) == 12
    assert {name for name in executors if name.startswith("documents.")} == {
        "documents.transcript",
        "documents.section_note",
        "documents.requirement_mapping",
        "documents.checklist_scope",
        "documents.analysis",
        "documents.category",
        "documents.segment",
        "documents.classification",
        # The read commits its reading and its type's master in one mutate;
        # the stamp writes the finished master into a schema and back-stamps
        # the readings it was built from. Splitting them is what makes a failed
        # read leave the type with no vocabulary rather than a partial one.
        "documents.read",
        "documents.stamp",
    }


GRN_SOURCE = (
    b"GOODS RECEIPT NOTE\nGRN2024004\nPurchase order P02024004\n"
    b"Vendor OfficeSupply Co. (V1022)\nReceipt date 29-Apr -2024\n"
    b"Quantity received 25\nReceipt status Received"
)


def _voucher_run(ws, voucher):
    return wait_run(
        ws,
        runner.start_command_run(
            ws,
            "auto",
            {
                "source": "tab_button",
                "text": "Analyze the selected goods receipt.",
                "goal_template": "document_analysis",
                "requested_outcomes": list(documents_workflow.FULL_DOCUMENT_OUTCOMES),
                "target_refs": [f"document:{voucher['id']}"],
            },
            context={"document_ids": [voucher["id"]], "action": "analyze"},
        )["id"],
    )


def _voucher_workspace(name: str, source: bytes = GRN_SOURCE, filename="GRN2024004.txt"):
    ws = workspaces.create_workspace(name)
    voucher = documents.add_document(ws, filename, source, category="evidence")
    documents.extract_document(ws, voucher["id"])
    return ws, voucher


def _excerpt_citations(source: str) -> list[dict]:
    """One citation per source line, so a fact can cite the line it appears on."""

    return [
        {"id": f"C{index}", "page": 1, "excerpt": line}
        for index, line in enumerate(source.splitlines(), start=1)
        if line.strip()
    ]


def _cited(source: str, needle: str) -> str:
    return next(
        citation["id"]
        for citation in _excerpt_citations(source)
        if needle in citation["excerpt"]
    )


def _value(raw: str, citation: str, status: str = "normalized") -> dict:
    return {"raw_value": raw, "normalization_status": status, "citation": citation}


def _grn_fragment(source: str, fields: list[dict]) -> dict:
    return {
        "record_kind": "procure_to_pay.goods_receipt",
        "classification_evidence": [_cited(source, "GOODS RECEIPT NOTE")],
        "identifiers": [
            {
                "kind": "procure_to_pay.goods_receipt_number",
                "value": _value("GRN2024004", _cited(source, "GRN2024004")),
            }
        ],
        "fields": fields,
    }


def _grn_response(source: str, fields: list[dict], **extra) -> dict:
    return {
        "summary_markdown": "The GRN records receipt of 25 kits. [C1]",
        "audit_notes_markdown": (
            "No observations were identified on the face of this record. [C1]"
        ),
        "citations": _excerpt_citations(source),
        "registry": cycle_vouching.DEFAULT_REGISTRY.reference("procure_to_pay").to_dict(),
        "record_fragments": [_grn_fragment(source, fields)],
        **extra,
    }


def _source_of(user: str) -> str:
    return user.split("RAW SOURCE CHUNK:\n", 1)[-1].split(
        "\n\nYour previous response", 1
    )[0].strip()


def test_a_narrative_rejects_markers_whose_excerpt_did_not_survive():
    """A dropped excerpt is a repair, and the stripped prose is the fallback."""

    result = {
        "summary_markdown": "## Summary\n\nApproval is required [C1].",
        "audit_notes_markdown": "## Audit notes\n\nNo specific observations.",
        # What survived: nothing. `C1` was declared, so it is named as the
        # excerpt problem it is rather than as an invented id.
        "citations": [],
    }

    with pytest.raises(
        document_workers.WorkerResponseValidationError,
        match="did not survive exact source validation",
    ) as raised:
        document_workers._narrative_bound_to_citations(
            result, declared_ids=["C1"]
        )

    # The allowance is finite. When it runs out the statement is committed
    # without the anchor it could not honour, rather than the document failing.
    assert raised.value.partial["summary_markdown"] == (
        "## Summary\n\nApproval is required."
    )


def test_a_marker_naming_a_citation_no_one_declared_is_reported_as_invented():
    with pytest.raises(
        document_workers.WorkerResponseValidationError,
        match=r"have no supplied citation: \[c9\]",
    ):
        document_workers._narrative_bound_to_citations(
            {
                "summary_markdown": "Approval is required [c1] on receipt [c9].",
                "audit_notes_markdown": "Obtain the delegation matrix [c1].",
                "citations": [{"id": "c1", "page": 1, "excerpt": "Approval"}],
            },
            declared_ids=["c1"],
        )


def test_stripping_a_marker_leaves_prose_rather_than_the_gap_it_sat_in():
    strip = document_workers._strip_unbound_markers

    # Spaced between two words, the marker owes one of the spaces back.
    assert strip("Approval [c9] is required.", {"c1"}) == "Approval is required."
    # Parked before the punctuation it was written for, it takes that spacing.
    assert strip("Attach receipts [c9].", {"c1"}) == "Attach receipts."
    assert strip("- [c9] Submit within 60 days.", {"c1"}) == (
        "- Submit within 60 days."
    )
    # A sentence the source had already ended keeps one full stop, not two.
    assert strip("It applies to Northstar (Pvt.) Ltd. [c9].", {"c1"}) == (
        "It applies to Northstar (Pvt.) Ltd."
    )
    # A bound marker is left exactly as it was, spacing included.
    assert strip("Approval is required [c1]. Receipts too [c9].", {"c1"}) == (
        "Approval is required [c1]. Receipts too."
    )


def test_a_bound_narrative_folds_marker_case_and_leaves_markdown_links_alone():
    bound = document_workers._narrative_bound_to_citations(
        {
            "summary_markdown": (
                "Approval is required [C1]. File it in the "
                "[Portal](https://example.test/portal)."
            ),
            "audit_notes_markdown": "Obtain the [approval list][ref] [c1].",
            "citations": [{"id": "c1", "page": 1, "excerpt": "Approval"}],
        }
    )

    # `[C1]` and `[c1]` name the same citation; a Markdown link names none.
    assert "[c1]" in bound["summary_markdown"]
    assert "[C1]" not in bound["summary_markdown"]
    assert "[Portal](https://example.test/portal)" in bound["summary_markdown"]
    assert "[approval list][ref]" in bound["audit_notes_markdown"]


def _analysis_milestone(ws, document_ids: list[str]) -> dict:
    """Project the document-analysis milestone for a finished run."""

    execution = DocumentWorkflowExecution.__new__(DocumentWorkflowExecution)
    execution.ws = ws
    execution.run = {
        "id": "run-milestone",
        "workflow": {
            "requested_outcomes": ["documents.analysis_generated"],
            "scope": {"document_ids": list(document_ids)},
        },
    }
    return execution.milestone_projection(
        ws,
        execution.run,
        # The projection reads only the capability's id; a full registered
        # capability would carry a scheduler's worth of unused bindings.
        SimpleNamespace(id="documents.analysis_generated"),
        {"units": []},
    )


def _metric(milestone: dict, label: str) -> int:
    return next(
        item["value"] for item in milestone["metrics"] if item["label"] == label
    )


def test_fully_covered_analyses_are_not_reported_as_partial():
    """Coverage is read from the analysis record, not from its envelope.

    `load_analysis` returns an envelope whose top level has no `coverage` key,
    so reading it there yielded None for every document and reported a clean run
    as entirely partial — one warning per analyzed document, every run.
    """

    ws = workspaces.create_workspace("Analysis coverage milestone")
    doc = documents.add_document(ws, "requisition.txt", b"Quantity 25 Kits")
    extracted = documents.extract_document(ws, doc["id"])
    document_analysis.persist_analysis(
        ws,
        doc,
        extracted,
        {
            "summary_markdown": "A purchase requisition for onboarding kits.",
            "audit_notes_markdown": "No specific observations.",
            "citations": [
                {
                    "id": "c1",
                    "page": 1,
                    "excerpt": "Quantity 25 Kits",
                    "source_sha1": doc["sha1"],
                }
            ],
        },
        provider="test",
        model="test",
        coverage={"state": "complete", "analyzed_pages": [1], "omitted_pages": []},
    )

    milestone = _analysis_milestone(ws, [doc["id"]])

    assert _metric(milestone, "Analyses generated") == 1
    assert _metric(milestone, "Partial coverage") == 0
    assert milestone["highlights"] == []
    assert milestone["status"] == "completed"


def test_the_analysis_milestone_counts_the_observations_it_recorded():
    """The notes this stage wrote are reported by this stage.

    They were once counted on the planning milestone, where a note about the
    client's own minutes sat under a headline saying the audit planning
    memorandum was ready and read as a defect in the memorandum.
    """

    ws = workspaces.create_workspace("Analysis observation milestone")
    doc = documents.add_document(ws, "sop.txt", b"Procurement SOP extract")
    extracted = documents.extract_document(ws, doc["id"])
    document_analysis.persist_analysis(
        ws,
        doc,
        extracted,
        {
            "summary_markdown": "An extract of the procurement SOP.",
            "audit_notes_markdown": (
                "## Drafting and governance observations\n"
                "- Governance metadata is not stated. Obtain the controlled header.\n"
                "- The Authority Matrix is referenced but not included. Obtain it.\n"
            ),
            "citations": [
                {
                    "id": "c1",
                    "page": 1,
                    "excerpt": "Procurement SOP extract",
                    "source_sha1": doc["sha1"],
                }
            ],
        },
        provider="test",
        model="test",
        coverage={"state": "complete", "analyzed_pages": [1], "omitted_pages": []},
    )

    milestone = _analysis_milestone(ws, [doc["id"]])

    assert _metric(milestone, "Observations recorded") == 2
    assert "They record 2 observations across 1 document." in milestone["summary"]
    # Observations are notes, not coverage gaps: they do not make the run dirty.
    assert milestone["status"] == "completed"


def test_an_analysis_that_found_nothing_says_nothing_about_observations():
    ws = workspaces.create_workspace("Analysis quiet milestone")
    doc = documents.add_document(ws, "note.txt", b"A short note")
    extracted = documents.extract_document(ws, doc["id"])
    document_analysis.persist_analysis(
        ws,
        doc,
        extracted,
        {
            "summary_markdown": "A short note.",
            "audit_notes_markdown": "No specific observations were identified.",
            "citations": [
                {
                    "id": "c1",
                    "page": 1,
                    "excerpt": "A short note",
                    "source_sha1": doc["sha1"],
                }
            ],
        },
        provider="test",
        model="test",
        coverage={"state": "complete", "analyzed_pages": [1], "omitted_pages": []},
    )

    milestone = _analysis_milestone(ws, [doc["id"]])

    assert _metric(milestone, "Observations recorded") == 0
    assert "They record" not in milestone["summary"]


def test_genuinely_partial_coverage_is_still_reported():
    ws = workspaces.create_workspace("Partial coverage milestone")
    doc = documents.add_document(ws, "minutes.txt", b"Procurement planning minutes")
    extracted = documents.extract_document(ws, doc["id"])
    document_analysis.persist_analysis(
        ws,
        doc,
        extracted,
        {
            "summary_markdown": "Minutes of the procurement planning meeting.",
            "audit_notes_markdown": "No specific observations.",
            "citations": [
                {
                    "id": "c1",
                    "page": 1,
                    "excerpt": "Procurement planning minutes",
                    "source_sha1": doc["sha1"],
                }
            ],
        },
        provider="test",
        model="test",
        coverage={
            "state": "partial",
            "analyzed_pages": [1],
            "omitted_pages": [2],
            "reason": "partial_coverage",
        },
    )

    milestone = _analysis_milestone(ws, [doc["id"]])

    assert _metric(milestone, "Partial coverage") == 1
    assert milestone["highlights"][0]["detail"] == "Only part of this document was covered."
    assert milestone["status"] == "completed_with_issues"


def _voucher_note_payload(observation: str, why: str, follow_up: str) -> dict:
    return {
        "audit_notes": [
            {
                "title": "Unit-cost arithmetic",
                "observation": observation,
                "why_it_matters": why,
                "follow_up": follow_up,
            }
        ],
        "citations": [
            {"id": "c7", "page": 1, "excerpt": "Quantity 25 Kits"},
            {"id": "c8", "page": 1, "excerpt": "Estimated unit cost (PKR) 80,000.00"},
            {"id": "c9", "page": 1, "excerpt": "Estimated total cost (PKR) 2,000,000.00"},
        ],
        "registry": {},
        "record_fragments": [],
    }


def test_structured_narrative_folds_marker_case_onto_the_supplied_id():
    payload = {
        "summary_sections": [
            {
                "heading": "Scope",
                "paragraphs": ["The policy covers procurement approvals [C1]."],
                "bullets": [],
            }
        ],
        "audit_notes": [],
        "citations": [{"id": "c1", "page": 1, "excerpt": "procurement approvals"}],
    }

    summary, _notes, contract = document_workers._structured_narrative(payload)

    assert contract == "structured_blocks_v1"
    assert "[c1]" in summary
    assert "[C1]" not in summary


def test_document_analysis_includes_vouchers_but_planning_default_excludes_them():
    """Standalone analysis and audit planning have intentionally different defaults."""
    ws = workspaces.create_workspace("Voucher scope isolation")
    policy = documents.add_document(
        ws, "Policy.txt", b"Purchases require documented approval.", category="policy"
    )
    voucher = documents.add_document(
        ws, "PV-1.txt", b"Voucher PV-1 for PKR 100.", category="evidence"
    )
    ws = workspaces.load_workspace(ws.id)

    default_scope = document_capabilities.resolve_document_scope(ws, {})
    assert policy["id"] in default_scope.document_ids
    assert voucher["id"] in default_scope.document_ids

    planning_scope = document_capabilities.resolve_document_scope(
        ws, {"document_scope_mode": "planning"}
    )
    assert policy["id"] in planning_scope.document_ids
    assert voucher["id"] not in planning_scope.document_ids

    # Naming it explicitly still selects it, under the voucher profile.
    named = document_capabilities.resolve_document_scope(
        ws, {"document_ids": [voucher["id"]]}
    )
    assert named.document_ids == (voucher["id"],)


def test_the_api_endpoints_dispatch_the_document_workflow(monkeypatch):
    ws, document = _policy_workspace("API dispatch")
    documents.extract_document(ws, document["id"])
    _fake_model(monkeypatch)

    from app.routes.document_routes import _analysis_command

    run = _analysis_command(ws, [document["id"]], "analyze", "auto")
    finished = wait_run(ws, run["id"])

    assert run["engine"] == store.WORKFLOW_ENGINE
    assert run["workflow"]["definition"] == documents_workflow.WORKFLOW_ID
    assert finished["status"] == "completed"
    scheduler = build_workflow_runner(
        ws, finished, runner.RunHandle(ws.id, finished["id"])
    )
    assert scheduler.registry is capability_registries.DOCUMENTS_REGISTRY


def test_planning_requests_the_same_declared_outcome(monkeypatch):
    ws, document = _policy_workspace("Planning dependency")
    documents.extract_document(ws, document["id"])
    fake = _fake_model(
        monkeypatch,
        {
            "agent:document_context": {
                "context": {
                    "objective": "Review procurement approvals",
                    "scope": "Procurement approvals",
                }
            }
        },
    )

    finished = wait_run(ws, runner.start_command_run(
        ws, "auto", {"source": "goal_template", "goal_template": "apm_only"}
    )["id"], timeout=30)

    stages = [stage["capability"] for stage in finished["workflow"]["stages"]]
    assert "documents.analysis_generated" in stages
    assert stages.index("documents.analysis_generated") < stages.index(
        "planning.context_ready"
    )
    assert _analysis_tags(fake).count(MAP_TAG) == 1
    assert document_analysis.generated_record(
        workspaces.load_workspace(ws.id), document["id"]
    )


def test_an_audit_without_documents_expands_no_document_unit(fake_agent_llm):
    ws = workspaces.create_workspace("Audit without documents")
    run = store.new_command_run(
        ws, "auto", {"source": "goal_template", "goal_template": "apm_only"}
    )
    assert resolve_route(ws, run) == "workflow"
    reloaded = store.load_run(ws, run["id"])

    scheduled = {stage["capability"] for stage in reloaded["workflow"]["stages"]}
    assert not any(
        capability_id.startswith("documents.") for capability_id in scheduled
    )
    # Every document capability the *APM closure* reaches is reused. That is a
    # narrower set than it was: an APM needs planning context, which needs prose
    # analyses, which under 4b.1 need no vocabulary — so an APM-only run no
    # longer drags the whole evidence read behind it. What still must hold is
    # that nothing it does reach expands a unit.
    reached = {
        capability_id
        for capability_id in capability_registries.REGISTRY_BY_WORKFLOW[
            audit_workflow.WORKFLOW_ID
        ].closure(["planning.apm_ready"])
        if capability_id.startswith("documents.")
    }
    assert reached
    assert reached <= set(reloaded["workflow"]["reused_capabilities"])


# --------------------------------------------------------------------------- #
# P9.11 — bounds and privacy
# --------------------------------------------------------------------------- #
def test_the_page_limit_bounds_coverage_and_records_the_omission(monkeypatch):
    ws, document = _policy_workspace("Page bound", text=LONG_PAGE)
    documents.extract_document(ws, document["id"])
    _fake_model(monkeypatch)
    run = _document_run(ws, [document["id"]])
    # A page bound the run persisted at routing time, so a resume cannot change
    # the coverage the artifact claims because the environment changed.
    run["workflow"]["scope"]["page_limit"] = 1
    store.save_run(ws, run)
    reloaded = store.load_run(ws, run["id"])

    _drive(ws, reloaded, "documents.analysis_chunks_ready")
    _drive(ws, reloaded, "documents.analysis_generated")

    analysis = document_analysis.load_analysis(
        workspaces.load_workspace(ws.id), document["id"]
    )
    assert analysis["generated"]["coverage"]["state"] == "complete"
    assert analysis["generated"]["coverage"]["analyzed_pages"] == [1]


def test_the_chunk_worker_only_ever_sees_the_chunk_it_was_supplied(monkeypatch):
    ws, document = _policy_workspace("Chunk isolation", text=LONG_PAGE)
    extracted = documents.extract_document(ws, document["id"])
    fake = _fake_model(monkeypatch)
    run = _document_run(ws, [document["id"]])
    _drive(ws, run, "documents.analysis_chunks_ready")

    chunks = document_analysis.analysis_chunks(extracted)
    map_calls = [call for call in fake.calls if call["tag"] == MAP_TAG]
    assert len(map_calls) == len(chunks)
    for call in map_calls:
        supplied = call["messages"][-1]["content"]
        body = supplied.split("RAW SOURCE CHUNK:\n", 1)[1]
        assert sum(chunk["text"] == body for chunk in chunks) == 1
        # No accumulating generated preamble: chunk units are independent, which
        # is what makes them resumable and safe to run concurrently.
        assert "GENERATED ORIENTATION" not in supplied
        # Internal storage filenames never reach the provider.
        assert document["file"] not in supplied


def test_malformed_map_json_names_the_position_and_quotes_the_region():
    """The map worker returns hand-written JSON, so escaping is a live failure.

    A real run lost its single repair turn to `only the "Agreed" decision` — an
    unescaped quote inside audit_notes_markdown — because the worker carried a
    private decoder that reported only "the response is not a valid JSON
    object". That locates nothing, so the same quote comes back in the same
    place. The voucher worker submits through a tool call and cannot hit this.
    """

    broken = (
        '{"summary_markdown": "## Summary\\n\\nFine.", '
        '"audit_notes_markdown": "The extract contains only the "Agreed" decision.", '
        '"citations": []}'
    )

    with pytest.raises(document_workers.WorkerResponseValidationError) as caught:
        document_workers._json_object(broken)

    message = caught.value.errors[0]
    assert "is not a valid JSON object:" in message
    assert "at character" in message
    # The region around the break is quoted, so the repair can see the quote.
    assert "Agreed" in message
    assert "escaped" in message


def test_map_json_still_accepts_a_fenced_object_and_rejects_a_non_object():
    fenced = '```json\n{"summary_markdown": "ok"}\n```'
    assert document_workers._json_object(fenced) == {"summary_markdown": "ok"}

    with pytest.raises(
        document_workers.WorkerResponseValidationError,
        match="must be a JSON object",
    ):
        document_workers._json_object('["not", "an", "object"]')


# ------------------------------------------------- partial dependency policy
def test_every_edge_in_the_document_graph_is_partial():
    """The rule the map states, enforced rather than restated.

    ``_PARTIAL_DEPENDENCIES`` opens with "every edge in this graph is partial"
    and once listed three of the seven. The four it omitted were the upstream
    ones, so a single failed sample failed its stage, blocked induction, blocked
    chunking, and blocked every analysis in the run. Prose cannot hold a map to a
    graph; this can.

    4b.1 briefly added an exception here and it was the wrong shape. A master
    built from eight of eighteen documents is not the type's vocabulary — true,
    and worth enforcing — but expressed as a *stage* edge it became a claim
    about the whole corpus. Measured on the treasury engagement: one bank
    statement failed on a dangling citation and blocked every stamp in the run,
    including two types whose documents had all read cleanly and agreed with
    each other.

    The guarantee moved to ``_types_awaiting_stamp``, which asks it per type —
    see ``test_a_failed_reading_stops_only_its_own_type_being_stamped``.
    """
    from app.agent.documents_execution import _PARTIAL_DEPENDENCIES
    from app.agent.workflows import documents as documents_workflow

    edges = {
        (capability, dependency)
        for capability, dependencies in documents_workflow.DEPENDENCIES.items()
        for dependency in dependencies
    }
    declared = {
        (capability, dependency)
        for capability, dependencies in _PARTIAL_DEPENDENCIES.items()
        for dependency in dependencies
    }

    assert edges - declared == set(), "these edges still block the whole run"
    assert declared - edges == set(), "these name a dependency the graph does not have"


def test_one_failed_reading_no_longer_blocks_the_rest_of_the_corpus():
    """The starvation this map exists to prevent, at the edges that had it.

    A failed unit leaves its stage ``failed``; without a partial edge every later
    capability is refused. Each of these re-expands against what the earlier
    stage actually produced, so a document nobody could read costs that document
    and nothing else.
    """
    from app.agent.documents_execution import _PARTIAL_DEPENDENCIES

    def may_proceed(capability_id: str, dependency_id: str) -> bool:
        return dependency_id in _PARTIAL_DEPENDENCIES.get(capability_id, set())

    assert may_proceed("documents.evidence_read", "documents.types_classified")
    assert may_proceed("documents.analysis_chunks_ready", "documents.categorized")
    assert may_proceed("documents.analysis_chunks_ready", "documents.pages_transcribed")
    assert may_proceed("documents.analysis_chunks_ready", "documents.text_ready")
    assert may_proceed("documents.types_classified", "documents.segmented")
    assert may_proceed("documents.segmented", "documents.categorized")
    assert may_proceed("documents.segmented", "documents.pages_transcribed")
    assert may_proceed("documents.categorized", "documents.pages_transcribed")
    assert may_proceed("documents.pages_transcribed", "documents.text_ready")


def test_a_failed_reading_stops_only_its_own_type_being_stamped():
    """The guarantee, asked per type rather than per stage.

    A vocabulary must never claim coverage it does not have: a type with an
    unread document is not offered for stamping, keeps its ``master_ref``
    readings, and is reported. But a type that read cleanly is stamped whatever
    happened to its neighbours — one bank statement failing costs the bank
    statements their schema and costs the payment instructions nothing.
    """
    from app.agent.capabilities.documents import (
        _types_awaiting_stamp, unread_documents_of_type,
    )

    ws = workspaces.create_workspace("Per-type stamp guard")
    read, unread = [
        documents.add_document(
            ws, f"{name}.txt", b"Invoice No. INV-1042", category="evidence"
        )
        for name in ("read", "unread")
    ], None
    other = documents.add_document(
        ws, "other.txt", b"Statement line", category="evidence"
    )
    for document in (*read, other):
        documents.extract_document(ws, document["id"])
    document_classification.assign(
        ws, read[0]["id"], "vendor_invoice", assigned_by="auditor", confidence="high"
    )
    document_classification.assign(
        ws, read[1]["id"], "vendor_invoice", assigned_by="auditor", confidence="high"
    )
    document_classification.assign(
        ws, other["id"], "bank_statement", assigned_by="auditor", confidence="high"
    )
    field = {
        "name": "invoice_number", "role": "identifier", "value_type": "identifier",
        "cardinality": "one", "verbatim": True, "confidence": "high", "label": "",
        "values": [{"record": 1, "entry": 1, "value": "INV", "citation": "1"}],
    }
    # One type fully read; the other missing a document.
    document_masters.apply_reading(
        ws, "bank_statement", document_id=other["id"], new_fields=[field]
    )
    document_masters.apply_reading(
        ws, "vendor_invoice", document_id=read[0]["id"], new_fields=[field]
    )
    ws = workspaces.load_workspace(ws.id)
    scope = {
        "document_ids": [item["id"] for item in (*read, other)],
        "document_scope_mode": "all",
    }

    assert unread_documents_of_type(ws, "vendor_invoice", scope) == [read[1]["id"]]
    assert unread_documents_of_type(ws, "bank_statement", scope) == []
    # The complete type is stamped; the incomplete one is withheld, not the
    # other way round and not both.
    assert _types_awaiting_stamp(ws, scope) == ["bank_statement"]


def test_an_unrelated_dependency_is_not_waved_through():
    """Partial is a property of these edges, not a blanket permission."""
    from app.agent.documents_execution import _PARTIAL_DEPENDENCIES

    assert "documents.text_ready" not in _PARTIAL_DEPENDENCIES.get(
        "documents.analysis_reviewed", set()
    )


def test_evidence_never_reaches_the_prose_pass():
    """What replaced the unstructured-voucher warning, and why it can go.

    That warning existed because completing ``_PARTIAL_DEPENDENCIES`` let a
    voucher whose type had no schema *reach* the chunk pass, where
    ``analysis_profile`` read it under ``standard``: a narrative analysis, not
    cycle evidence, and nothing about it said so. Trading a loud stop for a
    silent downgrade would have been the worse of the two.

    Under 4b.1 there is no shared stage left to fall through. Transaction
    evidence has its own pass and its own readiness, and the prose pass excludes
    it by category — so the downgrade is not reported, it is unreachable. This
    pins that, because a regression here would silently analyse every voucher
    twice under two vocabularies.
    """
    ws, voucher = _voucher_workspace("Evidence stays out of prose")
    document_classification.assign(
        ws, voucher["id"], "goods_receipt", assigned_by="auditor", confidence="high"
    )
    documents.extract_document(ws, voucher["id"])
    scope = {"document_ids": [voucher["id"]], "document_scope_mode": "all"}

    assert document_capabilities._prose_documents(ws, scope) == []
    assert document_capabilities._chunk_units(ws, scope) == []
    assert [
        unit.id.split(":")[-1]
        for unit in document_capabilities._evidence_read_units(ws, scope)
    ] == [voucher["id"]]


def test_planning_material_still_reaches_the_prose_pass():
    """The other side of the same gate. Excluding by category, not by type."""
    ws, policy = _policy_workspace("Policy stays prose")
    documents.extract_document(ws, policy["id"])
    scope = {"document_ids": [policy["id"]], "document_scope_mode": "all"}

    assert document_capabilities._prose_documents(ws, scope) == [policy["id"]]
    assert document_capabilities._evidence_read_units(ws, scope) == []


# ----------------------------------------------------------- narrative language
def test_document_analysis_narrative_language_validation():
    english_summary = "## Summary\n\nDealing is permitted between 09:00 and 17:00. [c1]"
    english_notes = "## Observations\n\nThe review date is not stated. [c1]"
    chinese_summary = "# 文档概述\n\n本摘录为《资金和投资政策》的一部分，文档参考TP/2023/04。[c1]"
    chinese_notes = "# 审阅观察\n\n政策目的和适用范围未明确，建议获取完整政策文档。[c1]"

    assert document_analysis.validate_analysis_text(
        {"summary_markdown": english_summary, "audit_notes_markdown": english_notes}
    ) == {"summary_markdown": english_summary, "audit_notes_markdown": english_notes}

    # Counterparty name in its own script inside English prose is allowed.
    borrowed = "## Summary\n\nThe deal confirms a trade with 中国银行 for USD 5m. [c1]"
    assert document_analysis.validate_analysis_text(
        {"summary_markdown": borrowed, "audit_notes_markdown": english_notes}
    )["summary_markdown"] == borrowed

    for payload, field in (
        ({"summary_markdown": chinese_summary, "audit_notes_markdown": english_notes}, "summary_markdown"),
        ({"summary_markdown": english_summary, "audit_notes_markdown": chinese_notes}, "audit_notes_markdown"),
    ):
        with pytest.raises(ValueError) as caught:
            document_analysis.validate_analysis_text(payload)
        assert field in str(caught.value) and "English" in str(caught.value)

    with pytest.raises(ValueError, match="blank"):
        document_analysis.validate_analysis_text(
            {"summary_markdown": "", "audit_notes_markdown": chinese_notes}
        )


# ----------------------------------------------------------- Phase 1 fixes
def test_category_task_completes_and_stage_titles_are_human_readable(monkeypatch):
    ws = workspaces.create_workspace("Category task completion")
    document = documents.add_document(
        ws,
        "Governance Policy.txt",
        b"All capital commitments above USD 50,000 require board approval.",
    )
    CATEGORY_TAG = "agent:document_category"
    _fake_model(
        monkeypatch,
        {
            CATEGORY_TAG: lambda _user: {
                "category": "policy",
                "confidence": "high",
                "rationale": "Governance policy document.",
            }
        },
    )
    finished = wait_run(
        ws,
        runner.start_command_run(
            ws,
            "auto",
            {
                "source": "tab_button",
                "text": "Analyze 1 selected document(s).",
                "goal_template": "document_analysis",
                "requested_outcomes": list(documents_workflow.FULL_DOCUMENT_OUTCOMES),
                "target_refs": [f"document:{document['id']}"],
            },
            context={"document_ids": [document["id"]], "action": "analyze"},
        )["id"],
    )
    assert finished["status"] == "completed"
    plan_stages = finished.get("plan", {}).get("stages") or []
    category_stage = next(
        (s for s in plan_stages if s.get("id") == "document_categories"),
        None,
    )
    assert category_stage is not None
    assert category_stage["title"] == "Document classification"
    category_tasks = category_stage.get("tasks") or []
    assert category_tasks
    assert all(t.get("status") == "completed" for t in category_tasks)


def test_reduction_prompt_strips_excerpts_and_reattaches_unique_citations(monkeypatch):
    ws, document = _policy_workspace("Compact reduction", text=LONG_PAGE)
    documents.extract_document(ws, document["id"])
    fake = _fake_model(monkeypatch)
    run = _document_run(ws, [document["id"]])

    _drive(ws, run, "documents.analysis_chunks_ready")
    _drive(ws, run, "documents.analysis_generated")

    reduce_calls = [call for call in fake.calls if call["tag"] == REDUCE_TAG]
    assert len(reduce_calls) == 1
    supplied_json = reduce_calls[0]["messages"][-1]["content"].split(
        "GENERATED CHUNK ANALYSES:\n", 1
    )[1]
    supplied = json.loads(supplied_json)
    assert len(supplied) > 1
    # Compact merge input omits verbatim excerpt text and hashes.
    for item in supplied:
        for citation in item.get("citations") or []:
            assert "excerpt" not in citation
            assert "excerpt_hash" not in citation
            assert "source_sha1" not in citation
            assert citation["id"].startswith("ac")

    generated = document_analysis.load_analysis(
        workspaces.load_workspace(ws.id), document["id"]
    )["generated"]
    citation_ids = [item["id"] for item in generated["citations"]]
    # Every chunk's citations remain globally unique and re-attached with full excerpts.
    assert len(citation_ids) == len(set(citation_ids)) == len(supplied)
    assert all(
        item.get("excerpt") and item.get("excerpt_hash") and item.get("source_sha1")
        for item in generated["citations"]
    )


def test_truncated_reduction_reports_lineage_partial_coverage_with_merge_budget(
    monkeypatch,
):
    from app.agent.context import ContextBudget, ContextPreset, ContextPrivacy, ContextRepresentation, ContextSelector, ContextSource, ContextSpec, PRESETS

    ws = workspaces.create_workspace("Lineage partial coverage")
    document = documents.add_document(
        ws,
        "Large Policy.txt",
        b"placeholder",
        category="policy",
    )
    pages = [
        {"page": idx, "text": f"Page {idx}: " + ("Approval rule text. " * 800)}
        for idx in range(1, 5)
    ]
    extracted = {
        "document_id": document["id"],
        "source_sha1": document["sha1"],
        "source_suffix": ".txt",
        "state": "extracted",
        "pages": pages,
    }
    monkeypatch.setattr(documents, "extract_document", lambda _ws, _id: extracted)
    monkeypatch.setattr(documents, "cached_extraction", lambda _ws, _id: extracted)

    def verbose_chunk(user: str) -> dict:
        source = _source_of(user)
        page = int(user.split("\nPAGE: ", 1)[1].splitlines()[0])
        return {
            "summary_markdown": f"## Page {page}\n\n" + ("Detailed summary. " * 100) + "[C1]",
            "audit_notes_markdown": f"## Notes {page}\n\nObtain evidence [C1].",
            "citations": [{"id": "C1", "page": page, "excerpt": source[:80].strip()}],
        }

    # Narrow the reduction budget so only the first two chunks fit contiguously.
    original_preset = PRESETS.get("documents.analysis_reduction")
    narrow_spec = ContextSpec(
        sources=(
            *(
                src
                for src in original_preset.spec.sources
                if src.id != "chunk_analyses"
            ),
            ContextSource(
                id="chunk_analyses",
                source_type="artifacts",
                required=True,
                selector=ContextSelector(selector_id="artifacts.current"),
                representations=(ContextRepresentation("summary"),),
                budget=ContextBudget(max_items=200, max_characters=4_500),
                contiguous=True,
            ),
        ),
        budget=ContextBudget(max_items=202, max_characters=14_500),
        privacy=ContextPrivacy(allow_document_text=True),
    )
    original_compile = PRESETS.compile
    monkeypatch.setattr(
        PRESETS,
        "compile",
        lambda preset_id: (
            narrow_spec
            if preset_id == "documents.analysis_reduction"
            else original_compile(preset_id)
        ),
    )

    _fake_model(monkeypatch, {MAP_TAG: verbose_chunk})
    run = _document_run(ws, [document["id"]])

    _drive(ws, run, "documents.analysis_chunks_ready")
    _drive(ws, run, "documents.analysis_generated")

    generated = document_analysis.load_analysis(
        workspaces.load_workspace(ws.id), document["id"]
    )["generated"]
    coverage = generated["coverage"]
    assert coverage["state"] == "partial"
    assert coverage["analyzed_pages"] == [1, 2]
    assert coverage["omitted_pages"] == [3, 4]
    assert {item["reason"] for item in coverage["omissions"]} == {"merge_budget"}
    assert any("merge budget" in w for w in run.get("warnings") or [])


def test_large_document_triggers_first_level_group_merge_with_two_level_lineage(
    monkeypatch,
):
    ws = workspaces.create_workspace("Two-level group merge")
    document = documents.add_document(
        ws,
        "Board Pack.txt",
        b"placeholder",
        category="policy",
    )
    pages = [
        {"page": idx, "text": f"Page {idx}: " + ("Board resolution detail. " * 650)}
        for idx in range(1, 5)
    ]
    extracted = {
        "document_id": document["id"],
        "source_sha1": document["sha1"],
        "source_suffix": ".txt",
        "state": "extracted",
        "pages": pages,
    }
    monkeypatch.setattr(documents, "extract_document", lambda _ws, _id: extracted)
    monkeypatch.setattr(documents, "cached_extraction", lambda _ws, _id: extracted)

    def verbose_chunk(user: str) -> dict:
        source = _source_of(user)
        page = int(user.split("\nPAGE: ", 1)[1].splitlines()[0])
        return {
            "summary_markdown": f"## Page {page}\n\n" + ("Board detail. " * 80) + "[C1]",
            "audit_notes_markdown": f"## Notes {page}\n\nObtain minutes [C1].",
            "citations": [{"id": "C1", "page": page, "excerpt": source[:80].strip()}],
        }

    fake = _fake_model(monkeypatch, {MAP_TAG: verbose_chunk})
    run = _document_run(ws, [document["id"]])
    # Use a small threshold so 4 chunks partition into 2 contiguous groups.
    run["workflow"]["scope"]["reduction_budget_characters"] = 3_500
    store.save_run(ws, run)

    scheduler = build_documents_workflow_runner(
        ws, run, runner.RunHandle(ws.id, run["id"])
    )
    scheduler.execute()

    group_calls = [call for call in fake.calls if call["tag"] == GROUP_MERGE_TAG]
    reduce_calls = [call for call in fake.calls if call["tag"] == REDUCE_TAG]
    assert len(group_calls) == 2
    assert len(reduce_calls) == 1

    # Root reduction consumed group digests, not leaf chunks directly.
    root_supplied = json.loads(
        reduce_calls[0]["messages"][-1]["content"].split(
            "GENERATED CHUNK ANALYSES:\n", 1
        )[1]
    )
    assert [item["chunk_id"] for item in root_supplied] == ["G-0001", "G-0002"]

    generated = document_analysis.load_analysis(
        workspaces.load_workspace(ws.id), document["id"]
    )["generated"]
    # Two-level lineage covers all 4 pages, and leaf excerpts were re-attached.
    assert generated["coverage"]["state"] == "complete"
    assert generated["coverage"]["analyzed_pages"] == [1, 2, 3, 4]
    assert generated["coverage"]["omitted_pages"] == []
    assert len(generated["citations"]) == 4
    assert all(
        item.get("excerpt") and item.get("excerpt_hash")
        for item in generated["citations"]
    )


# --------------------------------------------------------------------------- #
# Review fixes: failed group merges, page order, the opening chunk, budgets
# --------------------------------------------------------------------------- #
def _four_page_board_pack(ws, monkeypatch, *, first_page_scanned: bool = False):
    document = documents.add_document(
        ws, "Board Pack.txt", b"placeholder", category="policy"
    )
    pages = [
        {"page": idx, "text": f"Page {idx}: " + ("Board resolution detail. " * 650)}
        for idx in range(1, 5)
    ]
    if first_page_scanned:
        pages[0] = {
            "page": 1,
            "text": "",
            "characters": 0,
            "embedded_images": 1,
            "image_only": True,
        }
    extracted = {
        "document_id": document["id"],
        "source_sha1": document["sha1"],
        "source_suffix": ".txt",
        "state": "extracted",
        "pages": pages,
    }
    monkeypatch.setattr(documents, "extract_document", lambda _ws, _id: extracted)
    monkeypatch.setattr(documents, "cached_extraction", lambda _ws, _id: extracted)
    return document


def _verbose_chunk(user: str) -> dict:
    source = _source_of(user)
    page = int(user.split("\nPAGE: ", 1)[1].splitlines()[0])
    return {
        "summary_markdown": f"## Page {page}\n\n" + ("Board detail. " * 80) + "[C1]",
        "audit_notes_markdown": f"## Notes {page}\n\nObtain minutes [C1].",
        "citations": [{"id": "C1", "page": page, "excerpt": source[:80].strip()}],
    }


def test_failed_group_merge_is_reported_as_its_own_coverage_reason(monkeypatch):
    """A group whose merge failed is not a group the merge budget left out."""

    ws = workspaces.create_workspace("Failed group merge")
    document = _four_page_board_pack(ws, monkeypatch)

    def group_merge(user: str) -> dict:
        if "GROUP ID: G-0002" in user:
            raise llm.LLMError("the provider dropped this group")
        return _reduce_response(user)

    _fake_model(monkeypatch, {MAP_TAG: _verbose_chunk, GROUP_MERGE_TAG: group_merge})
    run = _document_run(ws, [document["id"]])
    run["workflow"]["scope"]["reduction_budget_characters"] = 3_500
    store.save_run(ws, run)
    build_documents_workflow_runner(
        ws, run, runner.RunHandle(ws.id, run["id"])
    ).execute()

    generated = document_analysis.load_analysis(
        workspaces.load_workspace(ws.id), document["id"]
    )["generated"]
    coverage = generated["coverage"]
    assert coverage["state"] == "partial"
    assert coverage["analyzed_pages"] == [1, 2]
    assert coverage["omitted_pages"] == [3, 4]
    assert {item["reason"] for item in coverage["omissions"]} == {
        document_executors.GROUP_MERGE_FAILED
    }
    saved = store.load_run(ws, run["id"])
    assert any("group consolidation failed" in warning for warning in saved["warnings"])
    assert not any("merge budget" in warning for warning in saved["warnings"])


def test_merge_inputs_follow_page_order_through_the_resolver():
    """A visual page sits between the text pages around it, not after them all."""

    from app.agent.context import ContextResolver, document_reduction_scope

    ws = workspaces.create_workspace("Merge input order")
    document = documents.add_document(
        ws, "Policy.txt", b"Page text for ordering.", category="policy"
    )

    def analysis(chunk_id: str, pages: list[int], modality: str = "text") -> dict:
        return {
            "chunk_id": chunk_id,
            "pages": pages,
            "modality": modality,
            "summary_markdown": f"## {chunk_id}\n\nDetail. [{chunk_id.lower()}-c1]",
            "audit_notes_markdown": "Obtain evidence.",
            "citations": [{"id": f"{chunk_id.lower()}-c1", "page": pages[0]}],
        }

    analyses = [
        analysis("AC-0002", [3, 4]),
        analysis("VISUAL-0002-abcdef123456", [2], "image"),
        analysis("AC-0001", [1]),
    ]
    scope = document_reduction_scope(ws, document["id"], analyses)
    _manifest, bundle = ContextResolver().resolve(
        ws,
        {
            "id": "documents.analysis_generated",
            "context": PRESETS.get("documents.analysis_reduction").spec,
        },
        {"id": f"document_analysis:{document['id']}"},
        scope,
    )
    supplied = [
        item.source_ref.rsplit(":", 1)[-1]
        for item in bundle.items
        if item.source_id == "chunk_analyses"
    ]
    assert supplied == ["AC-0001", "VISUAL-0002-abcdef123456", "AC-0002"]
    # The worker re-sorts what it is handed; it must keep the same order.
    assert [
        item["chunk_id"]
        for item in sorted(analyses, key=document_analysis.analysis_order_key)
    ] == supplied


def test_first_text_chunk_is_the_opening_chunk_when_page_one_is_a_scan(monkeypatch):
    ws = workspaces.create_workspace("Scanned cover")
    document = _four_page_board_pack(ws, monkeypatch, first_page_scanned=True)
    chunks = document_capabilities.chunk_specs(
        workspaces.load_workspace(ws.id), document["id"], {}
    )
    assert [chunk["pages"] for chunk in chunks] == [[2], [3], [4]]
    assert [chunk["opening"] for chunk in chunks] == [True, False, False]

    fake = _fake_model(monkeypatch, {MAP_TAG: _verbose_chunk})
    run = _document_run(ws, [document["id"]])
    _drive(ws, run, "documents.analysis_chunks_ready")
    openings = {
        int(call["messages"][-1]["content"].split("\nPAGE: ", 1)[1].splitlines()[0]):
        "DOCUMENT OPENING CHUNK: yes" in call["messages"][-1]["content"]
        for call in fake.calls
        if call["tag"] == MAP_TAG
    }
    assert openings == {2: True, 3: False, 4: False}


def test_full_audit_budget_counts_planned_group_merges():
    from app.agent import audit_execution

    ws = workspaces.create_workspace("Audit group budget")
    run = store.new_command_run(
        ws,
        "auto",
        {
            "source": "follow_up",
            "text": "Analyse the documents",
            "requested_outcomes": ["documents.analysis_generated"],
        },
    )
    assert resolve_route(ws, run) == "workflow"
    run = store.load_run(ws, run["id"])
    adapter = audit_execution.AuditWorkflowExecution(
        ws, run, runner.RunHandle(ws.id, run["id"])
    )
    sized: list[dict] = []
    adapter.update_limits = lambda payload, **_kwargs: sized.append(dict(payload))

    adapter._refresh_dynamic_limits()
    adapter.run["workflow"]["scope"]["document_analysis_groups"] = {
        "doc-a": [{"group_id": "G-0001"}, {"group_id": "G-0002"}],
        "doc-b": [{"group_id": "G-0001"}],
    }
    adapter._refresh_dynamic_limits()

    before, after = sized
    assert after["max_model_turns"] - before["max_model_turns"] == 3
    assert (
        after["max_estimated_prompt_tokens"] - before["max_estimated_prompt_tokens"]
        == 3 * 15_000
    )


def _scanned_pdf_bytes(page_count: int) -> bytes:
    """Create a real multi-page raster-only PDF with zero embedded text."""
    pages = [Image.new("RGB", (600, 400), "white") for _ in range(page_count)]
    buf = BytesIO()
    pages[0].save(
        buf,
        format="PDF",
        save_all=True,
        append_images=pages[1:],
    )
    return buf.getvalue()


def _install_vision_snapshot(monkeypatch, *, configured: bool = True) -> None:
    monkeypatch.setattr(
        llm,
        "model_profile_snapshot",
        lambda: {
            "text": {
                "name": "text",
                "provider": "local",
                "model": "test",
                "capabilities": [],
                "configuration_source": "test",
                "configured": True,
                "base_url": "http://local.test/v1",
                "profile_hash": f"sha256:{'1' * 64}",
                "unavailability_reason": None,
            },
            "vision": {
                "name": "vision",
                "provider": "local",
                "model": "test-vision",
                "capabilities": ["vision"] if configured else [],
                "configuration_source": "test",
                "configured": configured,
                "base_url": "http://local.test/v1",
                "profile_hash": f"sha256:{'2' * 64}",
                "unavailability_reason": (
                    None if configured else "No vision profile is configured."
                ),
            },
        },
    )


def test_visual_page_limit_scales_past_twenty_and_caps_cleanly():
    ws = workspaces.create_workspace("Large scanned PDF budget")
    document = documents.add_document(
        ws, "scanned-30.pdf", _scanned_pdf_bytes(30), category="policy"
    )
    documents.extract_document(ws, document["id"])
    loaded = workspaces.load_workspace(ws.id)

    # Stage A1: default limit is 500, so all 30 textless pages expand cleanly.
    pages = document_capabilities.transcribable_pages(loaded, document["id"], {})
    assert [entry["page"] for entry in pages] == list(range(1, 31))
    units = document_capabilities._pages_transcribed_units(
        loaded, {"document_ids": [document["id"]]}
    )
    assert len(units) == 30

    # An explicit smaller limit caps transcription and records omissions cleanly.
    capped_scope = {"document_ids": [document["id"]], "visual_page_limit": 10}
    assert [
        entry["page"]
        for entry in document_capabilities.transcribable_pages(
            loaded, document["id"], capped_scope
        )
    ] == list(range(1, 11))
    specs = document_capabilities.analysis_unit_specs(
        loaded, document["id"], capped_scope
    )
    assert [spec["page"] for spec in specs] == list(range(1, 11))
    run = store.new_command_run(
        loaded,
        "auto",
        {
            "source": "tab_button",
            "text": "Analyze capped scan",
            "goal_template": "document_analysis",
            "requested_outcomes": list(documents_workflow.FULL_DOCUMENT_OUTCOMES),
            "target_refs": [f"document:{document['id']}"],
        },
        context={**capped_scope, "action": "analyze"},
    )
    assert resolve_route(loaded, run) == "workflow"
    run = store.load_run(loaded, run["id"])
    adapter = DocumentWorkflowExecution(
        loaded, run, runner.RunHandle(loaded.id, run["id"])
    )
    coverage = adapter._coverage(
        document["id"],
        documents.cached_extraction(loaded, document["id"]),
        [],
        [],
        [],
    )
    limit_omissions = [
        item["page"]
        for item in coverage["omissions"]
        if item.get("reason") == "visual_page_limit_reached"
    ]
    assert limit_omissions == list(range(11, 31))


def test_scanned_pdf_transcribes_before_categorization_and_reuses_transcript(
    monkeypatch,
):
    ws = workspaces.create_workspace("Scanned policy transcription")
    document = documents.add_document(ws, "scanned-policy.pdf", _scanned_pdf_bytes(2))
    before_extract = documents.extract_document(ws, document["id"])
    original_text_sha = before_extract["extracted_text_sha1"]
    assert next(d for d in workspaces.load_workspace(ws.id).documents if d["id"] == document["id"])["text_state"] == "image_only"

    _install_vision_snapshot(monkeypatch)
    seen_category_prompts: list[str] = []

    def transcribe_handler(user: str) -> dict:
        if "page 2" in user.lower() or "document_page_images\n" in user and "#p2" in user:
            return {
                "transcription_markdown": (
                    "## Section 2\n\nAnnual review is performed by the Audit Committee "
                    "every Q4 and signed off by the Chair."
                ),
                "notes": "",
            }
        return {
            "transcription_markdown": (
                "## Board Procurement Policy\n\nDual approval is required for all "
                "expenditures above $50,000 before any commitment is made."
            ),
            "notes": "",
        }

    def category_handler(user: str) -> dict:
        seen_category_prompts.append(user)
        return {
            "category": "policy",
            "confidence": "high",
            "rationale": "States dual approval procurement rules.",
        }

    def packed_chunk_handler(user: str) -> dict:
        return {
            "summary_markdown": (
                "## Summary\n\nDual approval is required above $50,000 [C1] "
                "with annual Audit Committee review [C2]."
            ),
            "audit_notes_markdown": (
                "## Notes\n\nVerify dual approvals [C1] and Q4 Chair sign-off [C2]."
            ),
            "citations": [
                {
                    "id": "C1",
                    "page": 1,
                    "excerpt": "Dual approval is required for all expenditures above $50,000",
                },
                {
                    "id": "C2",
                    "page": 2,
                    "excerpt": "Annual review is performed by the Audit Committee",
                },
            ],
        }

    fake = _fake_model(
        monkeypatch,
        {
            "agent:document_page_transcription": transcribe_handler,
            "agent:document_category": category_handler,
            MAP_TAG: packed_chunk_handler,
        },
    )

    finished = wait_run(
        ws,
        runner.start_command_run(
            ws,
            "auto",
            {
                "source": "tab_button",
                "text": "Analyze scanned policy",
                "goal_template": "document_analysis",
                "requested_outcomes": list(documents_workflow.FULL_DOCUMENT_OUTCOMES),
                "target_refs": [f"document:{document['id']}"],
            },
            context={"document_ids": [document["id"]], "action": "analyze"},
        )["id"],
    )
    assert finished["status"] == "completed", [
        (s["capability"], s["status"], [(u["id"], u["status"], u.get("error")) for u in s.get("units") or []])
        for s in finished["workflow"]["stages"]
    ]
    assert not [c for c in fake.calls if c["tag"] == "agent:document_analysis_visual_map"]

    # Both pages transcribed once, before categorization, with zero duplicate visual calls.
    transcribe_calls = [
        c for c in fake.calls if c["tag"] == "agent:document_page_transcription"
    ]
    assert len(transcribe_calls) == 2
    assert any("Dual approval is required" in p for p in seen_category_prompts)

    loaded = workspaces.load_workspace(ws.id)
    extracted = documents.cached_extraction(loaded, document["id"])
    assert extracted["extracted_text_sha1"] == original_text_sha
    assert extracted["transcript_sha1"]
    for page in extracted["pages"]:
        assert page["text"] == ""
        assert page["transcript"]["markdown"]
        assert page["transcript"]["auditor_confirmed"] is False
        assert page["transcript"]["model"] == "test-vision"

    doc_meta = next(d for d in loaded.documents if d["id"] == document["id"])
    assert doc_meta["category"] == "policy"

    analysis = document_analysis.load_analysis(loaded, document["id"])
    effective = analysis["effective"]
    assert effective is not None
    assert effective["vision_used"] is True
    assert effective["citations"]
    assert all(
        c.get("evidence_kind") == "model_generated_transcription"
        and c.get("auditor_confirmed") is False
        for c in effective["citations"]
    )

    # Re-running with force=True reuses stored transcripts (0 new transcription calls).
    finished_again = wait_run(
        ws,
        runner.start_command_run(
            ws,
            "auto",
            {
                "source": "tab_button",
                "text": "Refresh scanned policy",
                "goal_template": "document_analysis",
                "requested_outcomes": list(documents_workflow.FULL_DOCUMENT_OUTCOMES),
                "target_refs": [f"document:{document['id']}"],
            },
            context={
                "document_ids": [document["id"]],
                "action": "refresh",
                "force": True,
            },
        )["id"],
    )
    assert finished_again["status"] == "completed"
    assert (
        len([c for c in fake.calls if c["tag"] == "agent:document_page_transcription"])
        == 2
    )


def test_transcription_validator_rejects_refusal_and_summary():
    from app.agent.workers import WorkerResponseValidationError

    request = SimpleNamespace(
        context=SimpleNamespace(
            items=(
                SimpleNamespace(
                    source_id="document_metadata",
                    source_ref="document:d1",
                    representation="current_artifact",
                    content={"document_id": "d1", "source_sha1": "abc"},
                    metadata={},
                ),
                SimpleNamespace(
                    source_id="document_page_images",
                    source_ref="document:d1#p1",
                    representation="page_image",
                    content={"page": 1, "tile_order": 0, "media_id": "m1"},
                    metadata={"page": 1, "tile_order": 0},
                ),
            ),
        ),
    )

    with pytest.raises(WorkerResponseValidationError, match="blank"):
        document_workers.validate_transcription_proposal(
            {"transcription_markdown": "   "}, request
        )
    with pytest.raises(WorkerResponseValidationError, match="refusal"):
        document_workers.validate_transcription_proposal(
            {"transcription_markdown": "I cannot transcribe this blurry scanned image."},
            request,
        )
    with pytest.raises(WorkerResponseValidationError, match="refusal"):
        document_workers.validate_transcription_proposal(
            {"transcription_markdown": "This page summarizes the procurement controls."},
            request,
        )
    valid = document_workers.validate_transcription_proposal(
        {"transcription_markdown": "Clause 1.1: Invoices require CFO approval.", "notes": ""},
        request,
    )
    assert valid["transcription_markdown"] == "Clause 1.1: Invoices require CFO approval."
    assert valid["blank_page"] is False

    blank_valid = document_workers.validate_transcription_proposal(
        {"transcription_markdown": "", "blank_page": True},
        request,
    )
    assert blank_valid["transcription_markdown"] == ""
    assert blank_valid["blank_page"] is True


def test_transcription_excludes_standalone_images_but_includes_evidence_pdfs():
    ws = workspaces.create_workspace("Transcription scope")
    img_buf = BytesIO()
    Image.new("RGB", (600, 400), "white").save(img_buf, format="PNG")
    png_doc = documents.add_document(ws, "chart.png", img_buf.getvalue())
    evidence_pdf = documents.add_document(
        ws, "invoice-scan.pdf", _scanned_pdf_bytes(2), category="evidence"
    )
    documents.extract_document(ws, png_doc["id"])
    documents.extract_document(ws, evidence_pdf["id"])
    loaded = workspaces.load_workspace(ws.id)

    assert document_capabilities.transcribable_pages(loaded, png_doc["id"], {}) == []
    assert [
        item["page"]
        for item in document_capabilities.transcribable_pages(loaded, evidence_pdf["id"], {})
    ] == [1, 2]


def test_scanned_pdf_without_vision_pauses_transcription_without_blocking_text_doc(
    monkeypatch,
):
    ws = workspaces.create_workspace("Mixed scanned and text without vision")
    scan_doc = documents.add_document(ws, "scan.pdf", _scanned_pdf_bytes(1))
    text_doc = documents.add_document(
        ws,
        "policy.txt",
        b"Procurement Policy: All purchases above $10,000 require director approval.",
        category="policy",
    )
    _install_vision_snapshot(monkeypatch, configured=False)
    _fake_model(monkeypatch)

    finished = wait_run(
        ws,
        runner.start_command_run(
            ws,
            "auto",
            {
                "source": "tab_button",
                "text": "Analyze mixed corpus",
                "goal_template": "document_analysis",
                "requested_outcomes": list(documents_workflow.FULL_DOCUMENT_OUTCOMES),
                "target_refs": [f"document:{scan_doc['id']}", f"document:{text_doc['id']}"],
            },
            context={"document_ids": [scan_doc["id"], text_doc["id"]], "action": "analyze"},
        )["id"],
    )
    assert finished["status"] == "completed_with_open_items"
    transcription_stage = next(
        s for s in finished["workflow"]["stages"] if s["capability"] == "documents.pages_transcribed"
    )
    assert any(
        u["status"] == "awaiting_confirmation"
        and u["error"] == document_executors.DOCUMENT_REQUIRES_VISION
        for u in transcription_stage["units"]
    )
    # The text policy was NOT blocked by the unconfigured vision profile.
    loaded = workspaces.load_workspace(ws.id)
    assert document_analysis.generated_record(loaded, text_doc["id"]) is not None


def test_scanned_evidence_voucher_transcribes_reads_with_images_and_stamps_provenance(
    monkeypatch,
):
    from app.agent.context import presets as context_presets

    ws = workspaces.create_workspace("Scanned evidence voucher")
    voucher = documents.add_document(
        ws, "invoice-scan.pdf", _scanned_pdf_bytes(1), category="evidence"
    )
    documents.extract_document(ws, voucher["id"])
    _install_vision_snapshot(monkeypatch)

    seen_read_prompts: list[str] = []
    seen_read_calls: list[dict] = []

    def transcribe_handler(_user: str) -> dict:
        return {
            "transcription_markdown": (
                "INVOICE INV-2026-009\nVendor: Acme Supplies\nAmount: USD 12,500.00\n"
                "Approved by: Finance Director (stamped)"
            ),
            "blank_page": False,
        }

    def read_handler(user: str) -> dict:
        seen_read_prompts.append(user)
        return {
            "records": [{"fields": []}],
            "document_fields": [],
            "new_fields": [
                {
                    "name": "invoice_number",
                    "role": "identifier",
                    "value_type": "identifier",
                    "description": "Invoice reference number",
                    "values": [
                        {"record": 1, "value": "INV-2026-009", "citation": "C1"}
                    ],
                },
                {
                    "name": "invoice_amount",
                    "role": "attribute",
                    "value_type": "amount",
                    "description": "Total invoice amount",
                    "values": [
                        {"record": 1, "value": "USD 12,500.00", "citation": "C2"}
                    ],
                },
            ],
            "renames": [],
            "citations": [
                {"id": "C1", "page": 1, "excerpt": "INVOICE INV-2026-009"},
                {"id": "C2", "page": 1, "excerpt": "Amount: USD 12,500.00"},
            ],
            "audit_notes": ["Verify stamp signature against authority matrix."],
        }

    fake = _fake_model(
        monkeypatch,
        {
            "agent:document_page_transcription": transcribe_handler,
            "agent:document_classification": {
                "document_type": "vendor_invoice",
                "confidence": "high",
                "rationale": "Vendor invoice with amount and approval stamp.",
            },
            "agent:document_evidence_read": read_handler,
        },
    )

    finished = wait_run(
        ws,
        runner.start_command_run(
            ws,
            "auto",
            {
                "source": "tab_button",
                "text": "Analyze scanned voucher",
                "goal_template": "document_analysis",
                "requested_outcomes": list(documents_workflow.FULL_DOCUMENT_OUTCOMES),
                "target_refs": [f"document:{voucher['id']}"],
            },
            context={"document_ids": [voucher["id"]], "action": "analyze"},
        )["id"],
    )
    assert finished["status"] == "completed", [
        (
            s["capability"],
            s["status"],
            [(u["id"], u["status"], u.get("error")) for u in s.get("units") or []],
        )
        for s in finished["workflow"]["stages"]
    ]
    loaded = workspaces.load_workspace(ws.id)
    # Evidence reader received BOTH the prefixed transcript text AND the page image.
    assert seen_read_prompts
    assert "[Page 1 — model transcription, not auditor-confirmed]" in seen_read_prompts[0]
    assert "INV-2026-009" in seen_read_prompts[0]
    read_calls = [c for c in fake.calls if c["tag"] == "agent:document_evidence_read"]
    assert len(read_calls) == 1
    assert any(
        isinstance(part, dict) and part.get("type") == "image_url"
        for msg in read_calls[0]["messages"]
        if isinstance(msg.get("content"), list)
        for part in msg["content"]
    )
    assert [
        item["page"]
        for item in document_capabilities.evidence_read_media(loaded, voucher["id"], {})
    ] == [1]

    # Citations landing on the transcript page carry model-transcription provenance.
    reading = document_analysis.generated_record(loaded, voucher["id"])
    assert reading is not None
    assert reading["analysis_profile"] == "structured"
    assert reading.get("vision_used") is True
    assert reading["citations"]
    assert all(
        c.get("evidence_kind") == "model_generated_transcription"
        and c.get("auditor_confirmed") is False
        for c in reading["citations"]
    )

    # read_over_window counts transcript characters against EVIDENCE_READ_CHARACTERS.
    documents.save_page_transcript(
        loaded,
        voucher["id"],
        1,
        {
            "markdown": "X" * (context_presets.EVIDENCE_READ_CHARACTERS + 200),
            "model": "test-vision",
            "profile_hash": "sha256:aaa",
        },
    )
    over = document_capabilities.read_over_window(
        workspaces.load_workspace(ws.id), voucher["id"], {}
    )
    assert over is not None
    assert "characters" in over


def test_forced_extract_and_forced_run_preserve_stored_transcripts(monkeypatch):
    ws = workspaces.create_workspace("Forced extract preserves transcripts")
    document = documents.add_document(
        ws, "scanned-policy.pdf", _scanned_pdf_bytes(2), category="policy"
    )
    documents.extract_document(ws, document["id"])
    documents.save_page_transcript(
        ws,
        document["id"],
        1,
        {
            "markdown": "Board policy: Dual approval required above $25,000.",
            "model": "test-vision",
            "profile_hash": "sha256:aaa",
        },
    )
    saved = documents.save_page_transcript(
        ws,
        document["id"],
        2,
        {
            "markdown": "Annual review is completed by the Audit Committee.",
            "model": "test-vision",
            "profile_hash": "sha256:aaa",
        },
    )
    before_sha = saved["transcript_sha1"]
    assert before_sha

    # Direct force=True re-extraction keeps transcripts and transcript_sha1 intact.
    reextracted = documents.extract_document(ws, document["id"], force=True)
    assert reextracted.get("transcript_sha1") == before_sha
    assert all(documents.page_has_transcript(p) for p in reextracted["pages"])

    # A forced workflow run (generation_mode="force") makes 0 transcription calls.
    _install_vision_snapshot(monkeypatch)
    fake = _fake_model(
        monkeypatch,
        {
            "agent:document_page_transcription": lambda _u: pytest.fail(
                "Forced analysis run must not re-transcribe settled pages"
            ),
            MAP_TAG: lambda _u: {
                "summary_markdown": "## Summary\n\nDual approval required. [C1]",
                "audit_notes_markdown": "## Notes\n\nCheck approvals. [C1]",
                "citations": [
                    {
                        "id": "C1",
                        "page": 1,
                        "excerpt": "Board policy: Dual approval required above $25,000.",
                    }
                ],
            },
        },
    )
    finished = wait_run(
        ws,
        runner.start_command_run(
            ws,
            "auto",
            {
                "source": "tab_button",
                "text": "Regenerate policy analysis",
                "goal_template": "document_analysis",
                "generation_mode": "force",
                "requested_outcomes": list(documents_workflow.FULL_DOCUMENT_OUTCOMES),
                "target_refs": [f"document:{document['id']}"],
            },
            context={"document_ids": [document["id"]], "action": "refresh"},
        )["id"],
    )
    assert finished["status"] == "completed"
    assert not [c for c in fake.calls if c["tag"] == "agent:document_page_transcription"]
    after = documents.cached_extraction(workspaces.load_workspace(ws.id), document["id"])
    assert after["transcript_sha1"] == before_sha

    # Only force_transcription=True re-expands settled pages.
    assert (
        document_capabilities._pages_transcribed_units(
            workspaces.load_workspace(ws.id),
            {"document_ids": [document["id"]], "generation_mode": "force"},
        )
        == []
    )
    assert (
        len(
            document_capabilities._pages_transcribed_units(
                workspaces.load_workspace(ws.id),
                {"document_ids": [document["id"]], "force_transcription": True},
            )
        )
        == 2
    )


def test_blank_page_transcription_settles_without_failing_or_retrying(monkeypatch):
    ws = workspaces.create_workspace("Blank separator page")
    document = documents.add_document(
        ws, "policy-with-blank.pdf", _scanned_pdf_bytes(2), category="policy"
    )
    documents.extract_document(ws, document["id"])
    _install_vision_snapshot(monkeypatch)

    def transcribe_handler(user: str) -> dict:
        if "PAGE: 2" in user:
            return {"transcription_markdown": "", "blank_page": True}
        return {
            "transcription_markdown": "Procurement Policy: All POs require manager sign-off.",
            "blank_page": False,
        }

    fake = _fake_model(
        monkeypatch,
        {
            "agent:document_page_transcription": transcribe_handler,
            MAP_TAG: lambda _u: {
                "summary_markdown": "## Summary\n\nPOs require manager sign-off. [C1]",
                "audit_notes_markdown": "## Notes\n\nTest PO sign-offs. [C1]",
                "citations": [
                    {
                        "id": "C1",
                        "page": 1,
                        "excerpt": "Procurement Policy: All POs require manager sign-off.",
                    }
                ],
            },
        },
    )

    finished = wait_run(
        ws,
        runner.start_command_run(
            ws,
            "auto",
            {
                "source": "tab_button",
                "text": "Analyze policy with blank page",
                "goal_template": "document_analysis",
                "requested_outcomes": list(documents_workflow.FULL_DOCUMENT_OUTCOMES),
                "target_refs": [f"document:{document['id']}"],
            },
            context={"document_ids": [document["id"]], "action": "analyze"},
        )["id"],
    )
    assert finished["status"] == "completed"
    loaded = workspaces.load_workspace(ws.id)
    extracted = documents.cached_extraction(loaded, document["id"])
    page2 = extracted["pages"][1]
    assert page2["transcript"]["blank"] is True
    assert page2["transcript"]["markdown"] == ""
    assert documents.page_transcription_settled(page2) is True
    assert documents.page_has_transcript(page2) is False
    doc_meta = next(d for d in loaded.documents if d["id"] == document["id"])
    assert document_capabilities._visual_page(doc_meta, extracted, page2, {}) == (False, None)
    assert document_capabilities._visual_page(
        doc_meta, extracted, page2, {}, keep_transcribed=True
    ) == (False, None)

    # Second run makes 0 transcription calls because the blank page is settled.
    before_calls = len(
        [c for c in fake.calls if c["tag"] == "agent:document_page_transcription"]
    )
    assert before_calls == 2
    assert (
        document_capabilities._pages_transcribed_ready(
            loaded, {"document_ids": [document["id"]]}
        ).satisfied
        is True
    )
    assert (
        document_capabilities._pages_transcribed_units(
            loaded, {"document_ids": [document["id"]]}
        )
        == []
    )


def test_run_level_visual_page_limit_caps_across_documents_and_reports_withheld(
    monkeypatch,
):
    ws = workspaces.create_workspace("Run-level visual page cap")
    doc_a = documents.add_document(
        ws, "scan-a.pdf", _scanned_pdf_bytes(3), category="policy"
    )
    doc_b = documents.add_document(
        ws, "scan-b.pdf", _scanned_pdf_bytes(3), category="policy"
    )
    documents.extract_document(ws, doc_a["id"])
    documents.extract_document(ws, doc_b["id"])
    loaded = workspaces.load_workspace(ws.id)
    first_id, second_id = sorted([doc_a["id"], doc_b["id"]])

    scope = {"document_ids": [doc_a["id"], doc_b["id"]], "visual_page_limit": 4}
    allowed, withheld = document_capabilities.transcription_plan(
        loaded, [doc_a["id"], doc_b["id"]], scope
    )
    assert len(allowed) == 4
    assert len(withheld) == 2
    assert [(item["document_id"], item["page"]) for item in withheld] == [
        (second_id, 2),
        (second_id, 3),
    ]
    assert len(document_capabilities._pages_transcribed_units(loaded, scope)) == 4
    readiness = document_capabilities._pages_transcribed_ready(loaded, scope)
    assert readiness.details["withheld_pages"] == 2
    assert readiness.details["coverage_bounded"] is True
    assert readiness.details["omission_reason"] == "visual_page_limit_reached"

    _install_vision_snapshot(monkeypatch)
    fake = _fake_model(
        monkeypatch,
        {
            "agent:document_page_transcription": lambda u: {
                "transcription_markdown": f"Policy clause on page ({u.splitlines()[1]}).",
                "blank_page": False,
            },
            MAP_TAG: lambda u: {
                "summary_markdown": "## Summary\n\nPolicy rule stated. [C1]",
                "audit_notes_markdown": "## Notes\n\nReview policy rule. [C1]",
                "citations": [
                    {
                        "id": "C1",
                        "page": 1,
                        "excerpt": "Policy clause on page",
                    }
                ],
            },
        },
    )
    finished = wait_run(
        ws,
        runner.start_command_run(
            ws,
            "auto",
            {
                "source": "tab_button",
                "text": "Analyze both scanned policies",
                "goal_template": "document_analysis",
                "requested_outcomes": list(documents_workflow.FULL_DOCUMENT_OUTCOMES),
                "target_refs": [f"document:{doc_a['id']}", f"document:{doc_b['id']}"],
            },
            context={**scope, "action": "analyze"},
        )["id"],
    )
    assert finished["status"] == "completed_with_open_items", finished.get("warnings")
    assert (
        len([c for c in fake.calls if c["tag"] == "agent:document_page_transcription"])
        == 4
    )
    assert not [c for c in fake.calls if c["tag"] == "agent:document_analysis_visual_map"]
    warnings = list(finished.get("warnings") or [])
    assert any("over the visual page limit (4)" in w for w in warnings), warnings

    # Second document's coverage reports pages 2 and 3 omitted with visual_page_limit_reached.
    after_ws = workspaces.load_workspace(ws.id)
    second_analysis = document_analysis.generated_record(after_ws, second_id)
    assert second_analysis is not None
    assert second_analysis["coverage"]["state"] == "partial"
    assert second_analysis["coverage"]["omitted_pages"] == [2, 3]
    assert {
        (item["page"], item["reason"])
        for item in second_analysis["coverage"]["omissions"]
    } >= {(2, "visual_page_limit_reached"), (3, "visual_page_limit_reached")}

    # Readiness after the 4 allowed pages finish still notes the 2 withheld pages.
    post_readiness = document_capabilities._pages_transcribed_ready(after_ws, scope)
    assert post_readiness.satisfied is True
    assert post_readiness.details["withheld_pages"] == 2
    assert post_readiness.details["coverage_bounded"] is True
    assert any("visual page limit" in reason for reason in post_readiness.reasons)


def test_unsupported_docx_scan_and_textless_doc_emit_warnings(monkeypatch):
    import zipfile

    buf = BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr(
            "word/document.xml",
            '<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body/></w:document>',
        )
        img = BytesIO()
        Image.new("RGB", (200, 200), "white").save(img, format="PNG")
        archive.writestr("word/media/image1.png", img.getvalue())

    ws = workspaces.create_workspace("Unsupported docx scan warning")
    docx_doc = documents.add_document(ws, "pasted-scan.docx", buf.getvalue())
    _install_vision_snapshot(monkeypatch)
    _fake_model(monkeypatch)

    finished = wait_run(
        ws,
        runner.start_command_run(
            ws,
            "auto",
            {
                "source": "tab_button",
                "text": "Analyze docx scan",
                "goal_template": "document_analysis",
                "requested_outcomes": list(documents_workflow.FULL_DOCUMENT_OUTCOMES),
                "target_refs": [f"document:{docx_doc['id']}"],
            },
            context={"document_ids": [docx_doc["id"]], "action": "analyze"},
        )["id"],
    )
    warnings = list(finished.get("warnings") or [])
    assert any("document_visual_source_unsupported" in w for w in warnings), warnings
    assert any("no_text_layer" in w for w in warnings), warnings


def test_document_analysis_context_allowlist_includes_visual_page_limit():
    from app.agent import routing

    assert "visual_page_limit" in routing.TEMPLATE_RUN_CONTEXT_KEYS["document_analysis"]


def test_workflow_feeds_structured_markdown_and_persists_markdown_citations(
    monkeypatch,
):
    """Stage C (2.2): map chunks send stored Markdown and committed citations retain origin."""
    ws, document = _policy_workspace("Structured Markdown workflow")
    extracted = documents.extract_document(ws, document["id"])
    raw_text = extracted["pages"][0]["text"]
    md_text = (
        "## **1. Approval Controls**\n\n"
        "| Threshold | Approver |\n"
        "|---|---|\n"
        "| Over PKR 5M | Board Risk<br>Committee |\n\n"
        f"{raw_text}"
    )
    # Attach structured markdown directly to cached extraction without altering text or sha.
    cache_file = documents.cache_path(ws, document["id"])
    updated = {
        **extracted,
        "layout_version": documents.LAYOUT_VERSION,
        "pages": [{**extracted["pages"][0], "markdown": md_text}],
    }
    cache_file.write_text(json.dumps(updated), encoding="utf-8")

    chunks = document_capabilities.chunk_specs(ws, document["id"], {"document_ids": [document["id"]]})
    assert len(chunks) == 1
    assert chunks[0]["text"] == md_text
    assert chunks[0]["segments"][0]["origin"] == "structured_markdown"

    seen_map_prompts: list[str] = []

    def _map_response(user: str) -> dict:
        seen_map_prompts.append(user)
        return {
            "summary_markdown": "## Summary\n\nBoard approval applies above PKR 5M [C1] and policy rules apply [C2].",
            "audit_notes_markdown": "## Notes\n\nInspect approvals [C1] [C2].",
            "citations": [
                {
                    "id": "C1",
                    "page": 1,
                    "excerpt": "Over PKR 5M Board Risk Committee",
                },
                {
                    "id": "C2",
                    "page": 1,
                    "excerpt": raw_text[:60].strip(),
                },
            ],
        }

    _fake_model(monkeypatch, {MAP_TAG: _map_response})
    finished = wait_run(
        ws,
        runner.start_command_run(
            ws,
            "auto",
            {
                "source": "tab_button",
                "text": "Analyze structured policy",
                "goal_template": "document_analysis",
                "requested_outcomes": list(documents_workflow.FULL_DOCUMENT_OUTCOMES),
                "target_refs": [f"document:{document['id']}"],
            },
            context={"document_ids": [document["id"]], "action": "analyze"},
        )["id"],
    )
    assert finished["status"] == "completed"
    assert seen_map_prompts and "| Over PKR 5M | Board Risk<br>Committee |" in seen_map_prompts[0]

    loaded = workspaces.load_workspace(ws.id)
    detail = document_analysis.load_analysis(loaded, document["id"])
    citations = detail["effective"]["citations"]
    assert len(citations) == 2
    assert all(c.get("origin") == "structured_markdown" for c in citations)
    # C1 lives only in the Markdown table (with <br>), C2 also maps unambiguously to raw text.
    table_cit = next(c for c in citations if "PKR 5M" in c["excerpt"])
    prose_cit = next(c for c in citations if "PKR 5M" not in c["excerpt"])
    assert "raw_start_character" not in table_cit
    assert prose_cit["raw_start_character"] == 0
    assert raw_text[prose_cit["raw_start_character"] : prose_cit["raw_end_character"]] == prose_cit["excerpt"]


def test_workflow_section_units_pass_heading_path_and_stable_unit_keys(monkeypatch):
    """Stage E (3.2): outline_ready feeds section-packed units with heading_path into chunk worker."""
    ws = workspaces.create_workspace("Section units workflow")
    doc_bytes = (
        b"# Outsourcing Policy\n\n"
        b"## 1. Governance\n\n"
        b"The Board of Directors approves the outsourcing policy annually.\n\n"
        b"## 2. Monitoring\n\n"
        b"Risk management monitors critical service providers every quarter.\n"
    )
    document = documents.add_document(ws, "policy.md", doc_bytes, category="policy")

    seen_prompts: list[str] = []

    def _map_response(user: str) -> dict:
        seen_prompts.append(user)
        return {
            "summary_markdown": "## Summary\n\nAnnual board approval and quarterly monitoring apply. [C1]",
            "audit_notes_markdown": "## Notes\n\nVerify board approval minutes. [C1]",
            "citations": [
                {
                    "id": "C1",
                    "page": 1,
                    "excerpt": "The Board of Directors approves the outsourcing policy annually.",
                }
            ],
        }

    _fake_model(monkeypatch, {MAP_TAG: _map_response})
    finished = wait_run(
        ws,
        runner.start_command_run(
            ws,
            "auto",
            {
                "source": "tab_button",
                "text": "Analyze policy with section units",
                "goal_template": "document_analysis",
                "requested_outcomes": list(documents_workflow.FULL_DOCUMENT_OUTCOMES),
                "target_refs": [f"document:{document['id']}"],
            },
            context={"document_ids": [document["id"]], "action": "analyze"},
        )["id"],
    )
    assert finished["status"] == "completed"
    assert seen_prompts and "SECTION PATH: Outsourcing Policy" in seen_prompts[0]

    loaded = workspaces.load_workspace(ws.id)
    specs = document_capabilities.chunk_specs(loaded, document["id"], {"document_ids": [document["id"]]})
    assert len(specs) == 1
    assert specs[0]["unit_text_sha"]
    assert specs[0]["unit_key"] == specs[0]["unit_text_sha"][:12]
    assert specs[0]["heading_path"] == ["Outsourcing Policy"]

    # Unit ID in the chunk stage uses the content-addressed unit_key.
    chunk_stage = next(
        stage
        for stage in finished["workflow"]["stages"]
        if stage["capability"] == "documents.analysis_chunks_ready"
    )
    assert specs[0]["unit_key"] in chunk_stage["units"][0]["id"]


def test_reduction_and_group_merge_ignore_model_invented_derived_text():
    """Merge/reduce never accept model-invented derived_text_markdown on text chunks."""
    from types import SimpleNamespace
    from app.agent.workers import documents as doc_workers

    def _req(chunk_derived: str):
        item = SimpleNamespace(
            source_id=doc_workers.CHUNK_ANALYSES_SOURCE_ID,
            content={
                "chunk_id": "AC-0001",
                "pages": [1],
                "modality": "text",
                "summary_markdown": "Policy requires Board approval. [ac01-c1]",
                "audit_notes_markdown": "Verify Board minutes. [ac01-c1]",
                "derived_text_markdown": chunk_derived,
                "citations": [{"id": "ac01-c1", "page": 1, "excerpt": "Board approval"}],
            },
        )
        return SimpleNamespace(
            context=SimpleNamespace(items=[item]),
            unit_input={"group_id": "G-0001"},
        )

    # Text-only chunk: even if the model hallucinates derived_text_markdown, it is stripped to "".
    validated = doc_workers.validate_reduction_proposal(
        {
            "derived_text_markdown": "Bloated duplicate prose " * 500,
            "abstract_markdown": "Concise executive abstract. [ac01-c1]",
            "summary_markdown": "Full summary. [ac01-c1]",
            "audit_notes_markdown": "Audit notes. [ac01-c1]",
        },
        _req(""),
    )
    assert validated["derived_text_markdown"] == ""
    assert validated["abstract_markdown"] == "Concise executive abstract. [ac01-c1]"

    # Visual chunk carrying real derived_text_markdown: preserved deterministically.
    validated_visual = doc_workers.validate_reduction_proposal(
        {
            "derived_text_markdown": "Model-invented prose that must be ignored",
            "summary_markdown": "Full summary. [ac01-c1]",
            "audit_notes_markdown": "Audit notes. [ac01-c1]",
        },
        _req("Verbatim visual transcript from page 1."),
    )
    assert validated_visual["derived_text_markdown"] == "Verbatim visual transcript from page 1."


def test_abstract_markdown_persisted_and_preferred_by_planning_context():
    """abstract_markdown is persisted on analyses and preferred by planning.context."""
    from app import document_context
    from app.agent.context import adapters

    ws = workspaces.create_workspace("Abstract planning context")
    doc = documents.add_document(ws, "policy.txt", b"Outsourcing policy requires annual Board review.", category="policy")
    extracted = documents.extract_document(ws, doc["id"])
    document_analysis.persist_analysis(
        ws,
        doc,
        extracted,
        {
            "abstract_markdown": "Short ~2k executive abstract for planning.",
            "summary_markdown": "Very long full summary " + ("detail " * 200),
            "audit_notes_markdown": "Audit notes for full view.",
            "citations": [],
        },
        provider="local",
        model="test",
        coverage={"state": "complete", "analyzed_pages": [1], "omitted_pages": [], "omissions": []},
    )
    loaded = workspaces.load_workspace(ws.id)
    abs_ctx = document_context.get_document_context(loaded, doc["id"], "abstract", record_activity=False)
    assert abs_ctx["content"] == "Short ~2k executive abstract for planning."

    candidates = adapters.planning_context_document_candidates(loaded, document_ids=[doc["id"]])
    assert len(candidates) == 1
    assert "Short ~2k executive abstract for planning." in candidates[0].representations["summary"]
    assert "Very long full summary" not in candidates[0].representations["summary"]


def test_a_picture_heavy_evidence_page_is_not_routed_for_transcription():
    """Layout routing serves prose analysis, and an evidence document never
    reaches it: its reading takes the page's text, so a transcript of a
    picture-heavy voucher page would be paid for and never read. A textless
    evidence page is still routed, since without a transcript it has no text."""
    ws = workspaces.create_workspace("Visual layout evidence")
    doc = documents.add_document(ws, "voucher.pdf", b"%PDF-1.4\n%%EOF", category="evidence")
    page = {
        "text": "PAYMENT VOUCHER PV-1 with a large stamp and signature image.",
        "markdown": "PAYMENT VOUCHER PV-1",
        "characters": 60,
        "image_only": False,
        "no_usable_text_no_image": False,
        "picture_share": 0.65,
        "headings": [],
    }
    extracted = {
        "document_id": doc["id"],
        "source_sha1": doc["sha1"],
        "source_suffix": ".pdf",
        "state": "extracted",
        "layout_version": documents.LAYOUT_VERSION,
        "extracted_text_sha1": "abc123",
        "pages": [
            {"page": 1, **page},
            {
                "page": 2,
                "text": "",
                "markdown": "",
                "characters": 0,
                "image_only": True,
                "no_usable_text_no_image": False,
                "picture_share": 1.0,
                "headings": [],
            },
        ],
    }
    documents.write_json_atomic(documents.cache_path(ws, doc["id"]), extracted)
    loaded = workspaces.load_workspace(ws.id)

    routed = document_capabilities.transcribable_pages(
        loaded, doc["id"], {"document_ids": [doc["id"]], "vision_configured": True}
    )
    assert [item["page"] for item in routed] == [2]
    assert not routed[0].get("visual_layout")


def test_visual_layout_page_routes_for_transcription_and_prefers_transcript():
    """Pages with picture_share >= DOCUMENT_VISUAL_PICTURE_SHARE route to transcription and prefer transcript in chunks."""
    ws = workspaces.create_workspace("Visual layout routing")
    doc = documents.add_document(ws, "flowchart.pdf", b"%PDF-1.4\n%%EOF", category="policy")
    extracted = {
        "document_id": doc["id"],
        "source_sha1": doc["sha1"],
        "source_suffix": ".pdf",
        "state": "extracted",
        "layout_version": documents.LAYOUT_VERSION,
        "extracted_text_sha1": "abc123",
        "pages": [
            {
                "page": 1,
                "text": "Normal text page with plenty of prose and only a small logo.",
                "markdown": "# Section 1\n\nNormal text page with plenty of prose and only a small logo.",
                "characters": 60,
                "image_only": False,
                "no_usable_text_no_image": False,
                "picture_share": 0.06,
                "headings": [],
            },
            {
                "page": 2,
                "text": "D\nE\nF\nE\nR\nR\nE\nD\n" * 20,
                "markdown": "<!-- Start of picture text -->\nD E F E R R E D",
                "characters": 320,
                "image_only": False,
                "no_usable_text_no_image": False,
                "picture_share": 0.65,
                "headings": [],
            },
        ],
    }
    documents.write_json_atomic(documents.cache_path(ws, doc["id"]), extracted)
    loaded = workspaces.load_workspace(ws.id)

    routed = document_capabilities.transcribable_pages(
        loaded, doc["id"], {"document_ids": [doc["id"]], "vision_configured": True}
    )
    assert [item["page"] for item in routed] == [2]
    assert routed[0]["visual_layout"] is True

    # Without a vision model a page with text is not routed: it stays in the
    # text chunks, so the stage is satisfied rather than waiting forever on a
    # transcription nothing can make, and it spends none of the visual budget.
    no_vision = {"document_ids": [doc["id"]], "vision_configured": False}
    assert document_capabilities.transcribable_pages(loaded, doc["id"], no_vision) == []
    assert capability_registries.build_documents_registry().get(
        "documents.pages_transcribed"
    ).readiness(loaded, no_vision).satisfied

    # Layout routing is for prose analysis only: an evidence reading of the
    # same page gets its text, not an image of it.
    assert document_capabilities.evidence_read_media(
        loaded, doc["id"], {"document_ids": [doc["id"]], "vision_configured": True}
    ) == []

    # Before transcription with vision configured: page 2 expands a visual unit and NO text chunk.
    vision_scope = {"document_ids": [doc["id"]], "vision_configured": True}
    specs_with_vision = document_capabilities.analysis_unit_specs(loaded, doc["id"], vision_scope)
    p2_text_with_vision = [
        s for s in specs_with_vision if s["modality"] == "text" and 2 in (s.get("pages") or [s["page"]])
    ]
    p2_visual_with_vision = [
        s for s in specs_with_vision if s["modality"] == "image" and s["page"] == 2
    ]
    assert p2_text_with_vision == []
    assert len(p2_visual_with_vision) == 1

    # Before transcription with no vision profile: page 2 stays in text chunks and no visual unit.
    no_vision_scope = {"document_ids": [doc["id"]], "vision_configured": False}
    specs_no_vision = document_capabilities.analysis_unit_specs(loaded, doc["id"], no_vision_scope)
    assert any(
        s["modality"] == "text" and 2 in (s.get("pages") or [s["page"]])
        for s in specs_no_vision
    )
    assert not any(s["modality"] == "image" and s["page"] == 2 for s in specs_no_vision)

    # After transcription: page 2 enters chunks with its vision transcript, not scrambled picture text,
    # and expands no duplicate visual unit even with vision configured.
    extracted["pages"][1]["transcript"] = {
        "markdown": "## 9.6 IT Outsourcing Flowchart\n\nBusiness Unit -> BITC -> APPROVED or DEFERRED.",
        "blank_page": False,
        "model": "test-vision",
    }
    documents.write_json_atomic(documents.cache_path(ws, doc["id"]), extracted)
    loaded2 = workspaces.load_workspace(ws.id)
    chunks_after = document_capabilities.chunk_specs(loaded2, doc["id"], vision_scope)
    combined_text = "\n".join(c["text"] for c in chunks_after)
    assert "BITC -> APPROVED or DEFERRED" in combined_text
    assert "<!-- Start of picture text -->" not in combined_text
    specs_after = document_capabilities.analysis_unit_specs(loaded2, doc["id"], vision_scope)
    assert not any(s["modality"] == "image" and s["page"] == 2 for s in specs_after)


def test_visual_layout_page_without_vision_records_text_only_coverage(monkeypatch):
    """Stage J (2.3): without vision, a picture_share >= 0.25 page runs as text and notes visual_layout_text_only."""
    ws = workspaces.create_workspace("Visual layout text-only coverage")
    doc = documents.add_document(ws, "sop.pdf", b"%PDF-1.4\n%%EOF", category="policy")
    p1 = "# 1. Scope\n\nThis procedure governs outsourcing arrangements."
    p2 = "Step A -> Step B -> Committee approval of outsourcing requests."
    extracted = {
        "document_id": doc["id"],
        "source_sha1": doc["sha1"],
        "source_suffix": ".pdf",
        "state": "extracted",
        "layout_version": documents.LAYOUT_VERSION,
        "extracted_text_sha1": "vis-text-only-sha1",
        "pages": [
            {
                "page": 1,
                "text": p1,
                "markdown": p1,
                "characters": len(p1),
                "image_only": False,
                "no_usable_text_no_image": False,
                "picture_share": 0.04,
                "headings": [{"text": "1. Scope", "level": 1}],
            },
            {
                "page": 2,
                "text": p2,
                "markdown": p2,
                "characters": len(p2),
                "image_only": False,
                "no_usable_text_no_image": False,
                "picture_share": 0.60,
                "headings": [],
            },
        ],
    }
    documents.write_json_atomic(documents.cache_path(ws, doc["id"]), extracted)
    monkeypatch.setattr(documents, "extract_document", lambda _ws, _id, force=False: extracted)
    monkeypatch.setattr(documents, "ensure_structure", lambda _ws, _id: extracted)

    def fake_chat(messages, **_kwargs):
        system = messages[0]["content"]
        if "[agent:document_analysis_map]" in system:
            return {
                "content": json.dumps(
                    {
                        "purpose": "Governs outsourcing steps.",
                        "requirements": [
                            {
                                "actor": "Committee",
                                "action": "Approve outsourcing requests.",
                                "timing_or_frequency": "not stated",
                                "threshold": "not stated",
                                "evidence_expected": "Approval minutes",
                                "citation_id": "c1",
                                "citation_ids": ["c1"],
                            }
                        ],
                        "defined_terms": [],
                        "roles": [],
                        "cross_references": [],
                        "exceptions": [],
                        "governance": {},
                        "notes": "Committee approves requests [c1].",
                        "citations": [
                            {
                                "id": "c1",
                                "page": 2,
                                "excerpt": "Committee approval of outsourcing requests.",
                            }
                        ],
                    }
                )
            }
        if "[agent:document_analysis_reduce]" in system:
            user_text = messages[-1]["content"]
            import re as _re
            match = _re.search(r"\[(ac\d+-c\d+)\]", user_text)
            cid = match.group(1) if match else "ac01-c1"
            return {
                "content": json.dumps(
                    {
                        "derived_text_markdown": "",
                        "abstract_markdown": f"Outsourcing requires committee approval [{cid}].",
                        "summary_markdown": f"Outsourcing requires committee approval [{cid}].",
                        "audit_notes_markdown": f"Confirm committee approval operated [{cid}].",
                    }
                )
            }
        raise AssertionError(f"Unexpected worker prompt: {system[:80]}")

    monkeypatch.setattr(llm, "chat", fake_chat)
    monkeypatch.setattr(
        llm,
        "agent_status",
        lambda: {"configured": True, "provider": "local", "model": "test-text"},
    )
    for key in ("AGENT_VISION_PROVIDER", "AGENT_VISION_MODEL", "AGENT_VISION_CAPABILITIES"):
        monkeypatch.delenv(key, raising=False)
    run = _document_run(ws, [doc["id"]])
    build_documents_workflow_runner(
        ws, run, runner.RunHandle(ws.id, run["id"])
    ).execute()
    finished = store.load_run(ws, run["id"])
    assert finished["status"] == "completed"
    loaded_analysis = document_analysis.load_analysis(ws, doc["id"])
    coverage = loaded_analysis["effective"]["coverage"]
    assert coverage["state"] == "complete"
    assert coverage["visual_layout_text_only"] is True
    assert coverage["visual_layout_text_only_pages"] == [2]
    assert {"page": 2, "reason": "visual_layout_text_only"} in (coverage.get("notes") or [])
    assert any("visual_layout_text_only" in str(w) for w in finished.get("warnings") or [])


def test_execute_document_analysis_enqueues_reindex_when_search_index_stale(monkeypatch):
    """Committing a document analysis enqueues background search reindex if manifest_state is stale."""
    from app import document_search
    from app.agent.executors import documents as doc_executors
    from app.agent.executors.model import ExecutorRequest

    document_ref = doc_executors.document_ref
    parent_hashes = doc_executors.parent_hashes

    ws = workspaces.create_workspace("Post-analysis reindex")
    doc = documents.add_document(ws, "policy.txt", b"Board approves outsourcing policy annually.", category="policy")
    extracted = documents.extract_document(ws, doc["id"])
    loaded = workspaces.load_workspace(ws.id)

    enqueued: list[tuple[list[str], str]] = []
    monkeypatch.setattr(document_search, "manifest_state", lambda _ws, _doc_id: {"state": "stale"})
    monkeypatch.setattr(
        document_search,
        "enqueue_indexing",
        lambda _ws, doc_ids, *, reason="upload": enqueued.append((list(doc_ids), reason)) or {},
    )

    ref = document_ref(doc["id"])
    req = ExecutorRequest(
        executor_id="documents.analysis",
        capability_id="documents.analysis_generated",
        unit_id=f"document_analysis:{doc['id']}",
        proposal={
            "abstract_markdown": "Short abstract.",
            "summary_markdown": "Board approves outsourcing policy annually.",
            "audit_notes_markdown": "Verify annual board minutes.",
            "derived_text_markdown": "",
            "citations": [],
            "coverage": {"state": "complete", "analyzed_pages": [1], "omitted_pages": [], "omissions": []},
        },
        expected_parents=parent_hashes(loaded, [ref]),
        expected_revision=loaded.revision,
    )
    target = doc_executors.DocumentAnalysisExecutorTarget(
        workspace=loaded,
        document_id=doc["id"],
        extracted=extracted,
        action="analyze",
        run_id="test-run",
    )
    doc_executors.execute_document_analysis(req, target)
    assert enqueued == [([doc["id"]], "analysis")]


# --------------------------------------------------------------------------- #
# Step 3.4 — two fixed merge levels by outline parent + outline in every merge
# --------------------------------------------------------------------------- #
def test_plan_document_groups_keeps_outline_parents_whole_and_descends_oversize_roots():
    from app.agent.context import compact_chunk_analysis, plan_document_groups
    from app.agent.context.manifest import supplied_size

    def make_chunk(chunk_id: str, page: int, heading_path: list[str], body: str) -> dict:
        return {
            "chunk_id": chunk_id,
            "pages": [page],
            "modality": "text",
            "heading_path": heading_path,
            "summary_markdown": body,
            "audit_notes_markdown": "Verify evidence.",
            "citations": [{"id": f"{chunk_id.lower()}-c1", "page": page}],
        }

    # Two sections of two chunks each. A flat greedy packer with budget ~3x
    # chunk size would pack [A1, A2, B1] and split Section B across two groups.
    # Outline-parent grouping keeps Section A and Section B whole.
    a1 = make_chunk("AC-0001", 1, ["1. Governance", "1.1 Board"], "Gov detail. " * 40)
    a2 = make_chunk("AC-0002", 2, ["1. Governance", "1.2 Committee"], "Gov detail. " * 40)
    b1 = make_chunk("AC-0003", 3, ["2. Risk", "2.1 Assessment"], "Risk detail. " * 30)
    b2 = make_chunk("AC-0004", 4, ["2. Risk", "2.2 Monitoring"], "Risk detail. " * 30)
    chunk_size = max(
        supplied_size(compact_chunk_analysis(item)).characters for item in (a1, a2, b1, b2)
    )
    # Fits 3 chunks flat, fits each 2-chunk section whole, cannot fit all 4.
    budget = int(chunk_size * 3.1)

    groups = plan_document_groups([a1, a2, b1, b2], max_characters=budget)
    assert [group["chunk_ids"] for group in groups] == [
        ["AC-0001", "AC-0002"],
        ["AC-0003", "AC-0004"],
    ]
    assert groups[0]["section_titles"] == ["1. Governance"]
    assert groups[1]["section_titles"] == ["2. Risk"]

    # When a single document-title root wraps the entire document, grouping
    # descends one level so child sections stay whole instead of degrading to
    # flat chunk packing.
    wrapped = [
        make_chunk("AC-0001", 1, ["Outsourcing Policy", "1. Governance", "1.1 Board"], "Gov detail. " * 40),
        make_chunk("AC-0002", 2, ["Outsourcing Policy", "1. Governance", "1.2 Committee"], "Gov detail. " * 40),
        make_chunk("AC-0003", 3, ["Outsourcing Policy", "2. Risk", "2.1 Assessment"], "Risk detail. " * 30),
        make_chunk("AC-0004", 4, ["Outsourcing Policy", "2. Risk", "2.2 Monitoring"], "Risk detail. " * 30),
    ]
    wrapped_budget = int(
        max(supplied_size(compact_chunk_analysis(item)).characters for item in wrapped)
        * 3.1
    )
    wrapped_groups = plan_document_groups(wrapped, max_characters=wrapped_budget)
    assert [group["chunk_ids"] for group in wrapped_groups] == [
        ["AC-0001", "AC-0002"],
        ["AC-0003", "AC-0004"],
    ]
    assert wrapped_groups[0]["section_titles"] == ["1. Governance"]
    assert wrapped_groups[1]["section_titles"] == ["2. Risk"]
    assert wrapped_groups[0]["parent_path"] == ["Outsourcing Policy", "1. Governance"]


def test_every_merge_and_reduction_request_carries_document_outline(monkeypatch):
    from app import document_outline
    from app.agent.context import load_manifest

    ws = workspaces.create_workspace("Outline in every merge")
    document = documents.add_document(
        ws,
        "Outsourcing Policy.txt",
        b"placeholder",
        category="policy",
    )
    pages = [
        {
            "page": 1,
            "text": "# 1. Summary of Changes\n\n" + ("Summary change item. " * 800),
            "markdown": "# 1. Summary of Changes\n\n" + ("Summary change item. " * 800),
            "headings": [{"level": 1, "text": "1. Summary of Changes"}],
        },
        {
            "page": 2,
            "text": "## 1.1 Effective Dates\n\n" + ("Effective date detail. " * 800),
            "markdown": "## 1.1 Effective Dates\n\n" + ("Effective date detail. " * 800),
            "headings": [{"level": 2, "text": "1.1 Effective Dates"}],
        },
        {
            "page": 3,
            "text": "# 2. Policy Body\n\n" + ("Board governance requirement. " * 800),
            "markdown": "# 2. Policy Body\n\n" + ("Board governance requirement. " * 800),
            "headings": [{"level": 1, "text": "2. Policy Body"}],
        },
        {
            "page": 4,
            "text": "## 2.1 Cloud Due Diligence\n\n" + ("Cloud security assessment. " * 800),
            "markdown": "## 2.1 Cloud Due Diligence\n\n" + ("Cloud security assessment. " * 800),
            "headings": [{"level": 2, "text": "2.1 Cloud Due Diligence"}],
        },
    ]
    extracted = {
        "document_id": document["id"],
        "source_sha1": document["sha1"],
        "source_suffix": ".txt",
        "state": "extracted",
        "layout_version": 2,
        "pages": pages,
    }
    monkeypatch.setattr(documents, "extract_document", lambda _ws, _id: extracted)
    monkeypatch.setattr(documents, "cached_extraction", lambda _ws, _id: extracted)
    document_outline.ensure_outline(ws, document["id"], force=True)

    def verbose_chunk(user: str) -> dict:
        source = _source_of(user)
        page = int(user.split("\nPAGE: ", 1)[1].splitlines()[0])
        excerpt = next(
            (line.strip() for line in source.splitlines() if line.strip() and not line.strip().startswith("#")),
            source[:80].strip(),
        )[:80]
        return {
            "purpose": f"Section on page {page} [C1].",
            "requirements": [
                {
                    "actor": "Board",
                    "action": f"Maintain requirement from page {page}",
                    "citation_ids": ["C1"],
                }
            ],
            "notes": f"Review evidence for page {page} [C1]. " + ("Detail. " * 160),
            "citations": [{"id": "C1", "page": page, "excerpt": excerpt}],
        }

    fake = _fake_model(monkeypatch, {MAP_TAG: verbose_chunk})
    run = _document_run(ws, [document["id"]])
    # Small enough to trigger two outline-aligned groups (Section 1 vs Section 2).
    run["workflow"]["scope"]["reduction_budget_characters"] = 3_500
    store.save_run(ws, run)

    scheduler = build_documents_workflow_runner(
        ws, run, runner.RunHandle(ws.id, run["id"])
    )
    scheduler.execute()

    group_calls = [call for call in fake.calls if call["tag"] == GROUP_MERGE_TAG]
    reduce_calls = [call for call in fake.calls if call["tag"] == REDUCE_TAG]
    assert len(group_calls) >= 2
    assert len(reduce_calls) == 1

    # Every level-1 merge call and the level-2 reduction call carry the full
    # document outline (including headings from outside that group's own pages).
    for call in [*group_calls, *reduce_calls]:
        user_msg = call["messages"][-1]["content"]
        assert "DOCUMENT OUTLINE" in user_msg
        assert "1. Summary of Changes" in user_msg
        assert "2. Policy Body" in user_msg
        assert "2.1 Cloud Due Diligence" in user_msg

    # Every group-merge and reduction context manifest records the selected
    # document_outline source.
    saved_run = store.load_run(ws, run["id"])
    merge_units = [
        unit
        for stage in saved_run["workflow"]["stages"]
        if stage["capability"] in {"documents.analysis_groups_merged", "documents.analysis_generated"}
        for unit in stage.get("units") or []
    ]
    assert merge_units
    for unit in merge_units:
        manifest_ref = unit.get("context_manifest") or {}
        manifest = load_manifest(ws, run["id"], manifest_ref)
        assert manifest is not None
        assert any(sel.source_id == "document_outline" for sel in manifest.selections)


def test_compact_outline_for_merge_caps_large_heading_lists():
    from app import document_outline

    large_outline = {
        "page_count": 1200,
        "fallback": False,
        "contents_pages": [2, 3],
        "embedded_documents": [
            {"title": "Part A", "start_page": 1, "end_page": 400, "printed_total": 400},
            {"title": "Part B", "start_page": 401, "end_page": 1200, "printed_total": 800},
        ],
        "headings": [
            {"level": 1, "text": f"Section {idx}: Detailed Governance Requirement", "page": idx}
            for idx in range(1, 301)
        ],
    }
    compact = document_outline.compact_outline_for_merge(large_outline, max_characters=7_500)
    assert compact is not None
    assert len(json.dumps(compact, separators=(",", ":"))) <= 7_600
    assert compact["page_count"] == 1200
    assert len(compact["embedded_documents"]) == 2
    assert compact["headings_omitted"] > 0






PLAN_MAP_TAG = "agent:plan_document_map"


def _planning_response(cid="c1"):
    return {
        "executive_summary": {"text": "Purchases require approval.", "citation_ids": [cid]},
        "developments": [],
        "outlook": [],
        "uncertainties": [],
        "risk_drivers": [{
            "driver": "Approval is required.",
            "possible_exposure": "If demand rises, approvals could delay purchases.",
            "planning_question": "Which units expect higher purchase volumes?",
            "citation_ids": [cid],
        }],
    }


def _planning_chunk(user):
    anchor = _chunk_response(user)["citations"][0]
    return {**_planning_response(), "citations": [{**anchor, "id": "c1"}]}


def test_plan_document_button_reuses_narrative_workflow_and_preserves_review(monkeypatch):
    from app import assistant_chats
    from app.routes.document_routes import _analysis_command

    ws = workspaces.create_workspace("Annual plan", kind="audit_plan")
    target = documents.add_document(ws, "Policy.txt", b"Purchases require approval.", category="policy")
    other = documents.add_document(ws, "Other.txt", b"Another policy.", category="policy")
    fake = _fake_model(monkeypatch, {PLAN_MAP_TAG: _planning_chunk})
    chat = assistant_chats.create_chat(ws)
    response = assistant_chats.send_message(ws, chat["id"], {
        "content": "Analyse Policy.txt.", "command": "analyze_documents",
        "source": "tab_button", "intent": "act", "request_id": "request-plan-reading",
        "run_context": {"document_ids": [target["id"]], "action": "analyze"},
    })
    run = wait_run(ws, response["outcome"]["run_id"])
    assert run["status"] == "completed"
    assert run["workflow"]["definition"] == documents_workflow.WORKFLOW_ID
    assert run["workflow"]["requested_outcomes"] == ["documents.analysis_generated"]
    assert set(run["workflow"]["state_at_resolution"]) == set(run["workflow"]["resolved_capabilities"])
    assert set(run["workflow"]["resolved_capabilities"]) == {
        "documents.text_ready", "documents.pages_transcribed", "documents.outline_ready",
        "documents.categorized", "documents.analysis_chunks_ready",
        "documents.analysis_groups_merged", "documents.analysis_generated",
    }
    assert _analysis_tags(fake) == [PLAN_MAP_TAG]
    ws = ws.reload()
    detail = document_analysis.load_analysis(ws, target["id"])
    reading = detail["effective"]
    assert reading["reading_profile"] == "annual_planning"
    assert reading["reading_profile_version"] == document_analysis.PLAN_PROMPT_VERSION
    assert reading["coverage"]["state"] == "complete"
    assert "## Emerging risks" in reading["summary_markdown"]
    assert reading["audit_notes_markdown"].startswith("- If demand rises")
    assert len(document_analysis.audit_observations(ws, target["id"])) == 1
    driver = reading["planning_reading"]["risk_drivers"][0]
    assert driver["citation_ids"] == [reading["citations"][0]["id"]] == ["ac01-c1"]
    assert document_analysis.current_section_notes(ws, target["id"])[0]["planning_reading"] == reading["planning_reading"]
    assert detail["status"]["analysis_validity_state"] == "current"
    assert not document_analysis.generated_record(ws, other["id"])
    active = detail["generated"]["id"]

    reused = wait_run(ws, _analysis_command(ws, [target["id"]], "analyze", "auto")["id"])
    assert reused["status"] == "completed"
    assert not reused["workflow"]["stages"]
    assert _analysis_tags(fake) == [PLAN_MAP_TAG]
    refreshed = wait_run(ws, _analysis_command(ws, [target["id"]], "refresh", "auto")["id"])
    assert refreshed["status"] == "completed"
    index = document_analysis.load_index(ws.reload(), target["id"])
    assert index["active_analysis_id"] == active
    assert index["candidate_analysis_id"] not in (None, active)


def test_plan_readings_report_skipped_evidence_and_do_not_induce_schemas(monkeypatch):
    from app.routes.document_routes import _analysis_command

    ws = workspaces.create_workspace("Mixed sources", kind="audit_plan")
    policy = documents.add_document(ws, "Policy.txt", b"Purchases require approval.", category="policy")
    receipt = documents.add_document(ws, "Receipt.txt", b"Receipt 100", category="evidence")
    fake = _fake_model(monkeypatch, {PLAN_MAP_TAG: _planning_chunk})
    run = wait_run(ws, _analysis_command(ws, [policy["id"], receipt["id"]], "analyze", "auto")["id"])
    assert run["status"] == "completed_with_open_items"
    assert "Skipped 1 transaction evidence document" in run["summary_markdown"]
    assert [c["tag"] for c in fake.calls] == [PLAN_MAP_TAG]
    assert document_analysis.generated_record(ws, policy["id"])
    assert not document_analysis.generated_record(ws, receipt["id"])
    with pytest.raises(workspaces.WorkspaceError, match="Evidence schemas"):
        _analysis_command(ws, [receipt["id"]], "revise_vocabulary", "auto")


def test_plan_document_goals_agree_across_discovery_preview_and_routing():
    from app.agent import commands, file_graph, loop_tools, operations

    ws = workspaces.create_workspace("Plan goals", kind="audit_plan")
    doc = documents.add_document(ws, "Policy.txt", b"Approval required.", category="policy")
    other = documents.add_document(ws, "Other.txt", b"Another policy.", category="policy")
    for item in (doc, other):
        documents.extract_document(ws, item["id"])
    goal = "documents.analysis_generated"
    assert commands.match_slash("/analyze documents", workspace_kind=ws.kind).id == "analyze_documents"
    assert file_graph.plan(ws, [f"document.{doc['id']}"]).outcomes == (goal,)
    offered = operations.artifact_operations("document", workspace_kind=ws.kind)["outcomes"]
    assert [(item["outcome"], item["workflow"]) for item in offered] == [(goal, documents_workflow.WORKFLOW_ID)]
    tools = loop_tools.LoopTools(SimpleNamespace(ws=ws, run={"context": {"document_ids": [doc["id"]]}}))
    preview = tools.plan_outcomes({"requested_outcomes": [goal]})
    assert preview["definition"] == documents_workflow.WORKFLOW_ID
    counts = {stage["capability"]: stage["units"] for stage in preview["stages"]}
    assert counts["documents.analysis_chunks_ready"] == 1
    for forbidden in set(documents_workflow.DEPENDENCIES) - {goal}:
        with pytest.raises(loop_tools.ToolError):
            tools.plan_outcomes({"requested_outcomes": [forbidden]})
        run = store.new_command_run(ws, "auto", {
            "source": "tab_button", "text": "Run", "requested_outcomes": [goal, forbidden],
        })
        assert resolve_route(ws, run) is None
        assert run["route"]["route"] == "unsupported"
    rebuild = store.new_command_run(
        ws, "auto", {"source": "tab_button", "text": "Rebuild", "goal_template": "document_analysis"},
        context={"action": "revise_vocabulary"},
    )
    assert resolve_route(ws, rebuild) is None


def test_plan_reading_replaces_legacy_profile_only_after_review(monkeypatch):
    from app.routes.document_routes import _analysis_command

    ws = workspaces.create_workspace("Existing plan", kind="audit_plan")
    doc = documents.add_document(ws, "Policy.txt", b"Purchases require approval.", category="policy")
    extracted = documents.extract_document(ws, doc["id"])
    with monkeypatch.context() as old:
        old.setattr(document_analysis, "reading_profile", lambda _: "audit_engagement")
        document_analysis.persist_analysis(
            ws, doc, extracted, {"summary_markdown": "Old reading", "audit_notes_markdown": "Audit."},
            model=None, provider=None,
        )
        document_analysis.set_review_state(ws, doc["id"], "reviewed")
    assert not document_capabilities.has_usable_analysis(ws, doc["id"])
    assert document_analysis.load_analysis(ws, doc["id"])["status"]["analysis_validity_state"] == "stale"
    fake = _fake_model(monkeypatch, {PLAN_MAP_TAG: _planning_chunk})
    run = wait_run(ws, _analysis_command(ws, [doc["id"]], "analyze", "auto")["id"])
    assert run["status"] == "completed"
    assert _analysis_tags(fake) == [PLAN_MAP_TAG]
    ws = ws.reload()
    detail = document_analysis.load_analysis(ws, doc["id"])
    assert detail["effective"]["summary_markdown"] == "Old reading"
    assert detail["candidate"]["reading_profile"] == "annual_planning"
    assert detail["status"]["planning_candidate_current"]
    assert not detail["status"]["has_analysis_overrides"]
    chunks = document_search.section_note_chunks(
        extracted, document_analysis.current_section_notes(ws, doc["id"])
    )
    assert any(
        "Which units" in item["note_text"] and item["note_citation_id"] == "ac01-c1"
        for item in chunks
    )
    with monkeypatch.context() as changed:
        changed.setattr(document_analysis, "PLAN_PROMPT_VERSION", "annual_planning:next")
        with pytest.raises(workspaces.WorkspaceError, match="Refresh this candidate"):
            document_analysis.accept_candidate(ws, doc["id"], detail)
    assert detail["candidate"]["cache_identity"] != detail["generated"]["cache_identity"]
    assert document_capabilities.has_usable_analysis(ws, doc["id"])
    accepted = document_analysis.accept_candidate(ws, doc["id"], detail)
    assert accepted["effective"]["id"] == detail["candidate"]["id"]
    assert accepted["status"]["analysis_validity_state"] == "current"
    assert accepted["review"]["review_state"] == "needs_review"
    edited = document_analysis.patch_review(ws, doc["id"], {
        "review_revision": accepted["review_revision"], "audit_notes_markdown": "- Revised by planner."
    })
    assert "planning_reading" not in edited["effective"]
    assert edited["generated"]["planning_reading"]
    monkeypatch.setattr(document_analysis, "PLAN_PROMPT_VERSION", "annual_planning:next")
    assert not document_capabilities.has_usable_analysis(ws, doc["id"])
    assert not document_analysis.current_section_notes(ws, doc["id"])


def test_plan_merge_and_reduction_keep_cited_points(monkeypatch):
    ws = workspaces.create_workspace("Plan group merge", kind="audit_plan")
    doc = documents.add_document(ws, "Minutes.txt", LONG_PAGE.encode(), category="policy")

    def verbose_chunk(user):
        result = _planning_chunk(user)
        result["developments"] = [{"text": "Approval required. " * 54, "citation_ids": ["c1"]}]
        return result

    def merge(user):
        return _planning_response(_first_supplied_citation_id(user))

    fake = _fake_model(monkeypatch, {
        PLAN_MAP_TAG: verbose_chunk,
        "agent:plan_document_group_merge": merge,
        "agent:plan_document_reduce": merge,
    })
    run = _document_run(ws, [doc["id"]])
    run["workflow"]["scope"]["reduction_budget_characters"] = 3800
    store.save_run(ws, run)
    build_documents_workflow_runner(ws, run, runner.RunHandle(ws.id, run["id"])).execute()
    tags = _analysis_tags(fake)
    assert "agent:plan_document_group_merge" in tags
    assert tags[-1] == "agent:plan_document_reduce"
    assert not {MAP_TAG, GROUP_MERGE_TAG, REDUCE_TAG}.intersection(tags)
    reading = document_analysis.generated_record(ws.reload(), doc["id"])
    assert reading["coverage"]["state"] == "complete"
    assert reading["planning_reading"]["executive_summary"]["citation_ids"] == ["ac01-c1"]
    assert all(item["excerpt"] for item in reading["citations"])
    note = document_analysis.current_section_notes(ws, doc["id"])[0]
    moved = document_workers.reprefix_section_note(note, "AC-0099")
    assert moved["planning_reading"]["risk_drivers"][0]["citation_ids"] == ["ac99-c1"]
    assert "[ac99-c1]" in moved["abstract_markdown"]


def test_plan_visual_reading_can_have_no_implications(monkeypatch):
    from app.routes.document_routes import _analysis_command

    ws = workspaces.create_workspace("Plan visual", kind="audit_plan")
    image = BytesIO()
    Image.new("RGB", (900, 600), "white").save(image, format="PNG")
    doc = documents.add_document(ws, "Chart.png", image.getvalue(), category="background")
    _install_vision_snapshot(monkeypatch)
    result = {
        **_planning_response(),
        "risk_drivers": [],
        "transcription_markdown": "Purchases require approval.",
        "citations": [{"id": "c1", "kind": "visual", "page": 1, "tile_order": 0,
                       "description": "The approval label appears under purchases."}],
    }
    fake = _fake_model(monkeypatch, {"agent:plan_document_visual": result})
    run = wait_run(ws, _analysis_command(ws, [doc["id"]], "analyze", "auto")["id"])
    assert _analysis_tags(fake) == ["agent:plan_document_visual"]
    assert run["status"] == "completed"
    reading = document_analysis.generated_record(ws.reload(), doc["id"])
    assert reading["planning_reading"]["executive_summary"]["citation_ids"] == ["v001-c1"]
    assert reading["derived_text_markdown"] == result["transcription_markdown"]
    assert document_analysis.audit_observations(ws, doc["id"]) == []


@pytest.mark.parametrize("invalid", ["missing_id", "bad_quote", "missing_question"])
def test_plan_rejects_unsupported_implications_even_after_repair(monkeypatch, invalid):
    from app.routes.document_routes import _analysis_command

    ws = workspaces.create_workspace("Plan invalid", kind="audit_plan")
    doc = documents.add_document(ws, "Policy.txt", b"Purchases require approval.", category="policy")
    result = _planning_response()
    result["citations"] = [{"id": "c1", "page": 1, "excerpt": "Purchases require approval."}]
    driver = result["risk_drivers"][0]
    if invalid == "missing_question":
        del driver["planning_question"]
    else:
        driver["citation_ids"] = ["c2"]
        if invalid == "bad_quote":
            result["citations"].append({"id": "c2", "page": 1, "excerpt": "Invented words."})
    fake = _fake_model(monkeypatch, {PLAN_MAP_TAG: result})
    wait_run(ws, _analysis_command(ws, [doc["id"]], "analyze", "auto")["id"])
    assert _analysis_tags(fake) == [PLAN_MAP_TAG] * 2
    assert not document_analysis.generated_record(ws.reload(), doc["id"])
    assert not document_analysis.current_section_notes(ws, doc["id"])
