"""Tests for the Phase 0 document-analysis measurement harness."""

from __future__ import annotations

import json
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from scripts.document_analysis_report import build_report, format_report


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def test_build_report_reproduces_counts_and_lineage(tmp_path: Path):
    ws = tmp_path / "ws"
    run_id = "20261201-054519-test"
    run_dir = ws / "AgentRuns" / run_id

    _write_json(ws / "workspace.json", {"id": "ws_test", "name": "Test"})
    _write_json(
        ws / "Documents" / ".status.json",
        {
            "entries": {
                "doc1": {"search_index_state": "stale"},
                "doc2": {"search_index_state": "ready"},
            }
        },
    )
    _write_json(
        ws / "Documents" / ".extracted" / "doc1.json",
        {
            "pages": [
                {"page": 1, "text": "alpha", "image_only": False},
                {"page": 2, "text": "beta", "image_only": False},
                {"page": 3, "text": "", "image_only": True},
            ]
        },
    )
    _write_json(
        ws / "Documents" / ".extracted" / "doc2.json",
        {
            "pages": [
                {"page": 1, "text": "gamma", "image_only": False},
                {"page": 2, "text": "delta", "image_only": False},
            ]
        },
    )
    _write_json(
        ws / "Documents" / ".analysis" / "doc1" / "generated" / "DA-1.json",
        {
            "id": "DA-1",
            "citations": [
                {"id": "c1", "page": 1, "excerpt": "alpha"},
                {"id": "c1", "page": 2, "excerpt": "beta"},
                {"id": "c2", "page": 2, "excerpt": "beta2"},
            ],
            "coverage": {
                "state": "partial",
                "analyzed_pages": [1, 2],
                "omitted_pages": [3],
                "omissions": [{"page": 3, "reason": "document_requires_vision"}],
            },
        },
    )
    _write_json(
        ws / "Documents" / ".analysis" / "doc2" / "generated" / "DA-2.json",
        {
            "id": "DA-2",
            "citations": [
                {"id": "ac01-c1", "page": 1, "excerpt": "gamma"},
                {"id": "ac01-c2", "page": 2, "excerpt": "delta"},
            ],
            "coverage": {
                "state": "complete",
                "analyzed_pages": [1, 2],
                "lineage_pages": [1, 2],
                "omitted_pages": [],
                "omissions": [],
            },
        },
    )
    _write_json(
        run_dir / "contexts" / "document_analysis%3Adoc1.json",
        {
            "selections": [
                {"source_id": "document_metadata", "source_ref": "document:doc1"},
                {"source_id": "chunk_analyses", "source_ref": "document:doc1:chunk:AC-0001"},
            ],
            "omissions": [
                {"source_id": "chunk_analyses", "source_ref": "document:doc1:chunk:AC-0002", "reason": "size"},
            ],
        },
    )
    _write_json(
        run_dir / "contexts" / "document_analysis%3Adoc2.json",
        {
            "selections": [
                {"source_id": "document_metadata", "source_ref": "document:doc2"},
                {"source_id": "chunk_analyses", "source_ref": "document:doc2:chunk:AC-0001"},
            ],
            "omissions": [],
        },
    )
    _write_json(
        run_dir / "run.json",
        {
            "id": run_id,
            "status": "completed_with_open_items",
            "started": "2026-12-01T05:45:20+00:00",
            "finished": "2026-12-01T05:46:20+00:00",
            "usage": {
                "llm_turns": 7,
                "prompt_tokens": 1000,
                "completion_tokens": 500,
                "model_calls_by_worker": {
                    "agent:document_category": 2,
                    "agent:document_analysis_map": 3,
                    "agent:document_analysis_reduce": 2,
                },
            },
            "artifacts": [
                {"kind": "document_analysis", "id": "doc1", "semantic_id": "DA-1"},
                {"kind": "document_analysis", "id": "doc2", "semantic_id": "DA-2"},
            ],
            "context_reads": [
                {"documents": [{"document_id": "doc1", "name": "First.pdf"}]},
                {"documents": [{"document_id": "doc2", "name": "Second.pdf"}]},
            ],
            "workflow": {
                "definition": "documents_workflow_v1",
                "stages": [
                    {
                        "capability": "documents.analysis_chunks_ready",
                        "units": [
                            {"id": "document_chunk:doc1:ac-0001", "kind": "document_chunk_analysis", "parent_refs": ["document:doc1"], "status": "succeeded", "attempts": 1},
                            {"id": "document_chunk:doc1:ac-0002", "kind": "document_chunk_analysis", "parent_refs": ["document:doc1"], "status": "succeeded", "attempts": 1},
                            {"id": "document_visual_page:doc1:3", "kind": "document_visual_page_analysis", "parent_refs": ["document:doc1"], "status": "awaiting_confirmation", "attempts": 1},
                            {"id": "document_chunk:doc2:ac-0001", "kind": "document_chunk_analysis", "parent_refs": ["document:doc2"], "status": "succeeded", "attempts": 1},
                        ],
                    },
                    {
                        "capability": "documents.analysis_generated",
                        "units": [
                            {"id": "document_analysis:doc1", "kind": "document_analysis_reduction", "parent_refs": ["document:doc1"], "status": "awaiting_confirmation", "attempts": 1, "proposal_sidecar": {"path": "p1"}, "context_manifest": {"path": "contexts/document_analysis%3Adoc1.json"}},
                            {"id": "document_analysis:doc2", "kind": "document_analysis_reduction", "parent_refs": ["document:doc2"], "status": "succeeded", "attempts": 1, "proposal_sidecar": {"path": "p2"}, "context_manifest": {"path": "contexts/document_analysis%3Adoc2.json"}},
                        ],
                    },
                ],
            },
        },
    )

    report = build_report(ws, run_id)
    assert report["total_calls"] == 7
    assert report["map_calls"] == 3
    assert report["merge_calls"] == 2
    assert report["vision_calls"] == 0
    assert report["wall_seconds"] == 60.0
    assert report["prompt_tokens"] == 1000
    assert report["completion_tokens"] == 500

    by_id = {item["document_id"]: item for item in report["documents"]}
    assert by_id["doc1"]["pages_with_text"] == 2
    assert by_id["doc1"]["reached_source"] == "citations"
    assert by_id["doc1"]["reached_pages"] == [1, 2]
    assert by_id["doc1"]["chunks_selected_for_reduction"] == 1
    assert by_id["doc1"]["chunks_omitted_for_reduction"] == 1
    assert by_id["doc1"]["citations_total"] == 3
    assert by_id["doc1"]["citations_distinct_ids"] == 2
    assert by_id["doc1"]["search_index_state"] == "stale"

    assert by_id["doc2"]["reached_source"] == "lineage"
    assert by_id["doc2"]["citations_distinct_ids"] == 2
    assert by_id["doc2"]["search_index_state"] == "ready"

    rendered = format_report(report)
    assert "First.pdf" in rendered
    assert "2/3 distinct" in rendered
