"""Read-only measurement report for a durable document-analysis run.

Reads ``AgentRuns/<run>/run.json``, its reduction context manifests,
``Documents/.analysis/<id>/generated/*.json``, ``Documents/.extracted/<id>.json``,
and ``Documents/.status.json`` so every phase can be measured identically.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

# Allow running directly as ``python backend/scripts/document_analysis_report.py``.
_BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from app import config  # noqa: E402


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _elapsed_seconds(started: str | None, finished: str | None) -> float | None:
    if not started or not finished:
        return None
    try:
        start_dt = datetime.fromisoformat(started.replace("Z", "+00:00"))
        end_dt = datetime.fromisoformat(finished.replace("Z", "+00:00"))
    except ValueError:
        return None
    return round(max(0.0, (end_dt - start_dt).total_seconds()), 2)


def _resolve_workspace_root(workspace_arg: str) -> Path:
    candidate = Path(workspace_arg)
    if (candidate / "workspace.json").is_file():
        return candidate.resolve()
    data_root = config.data_root()
    users_dir = data_root / "Users"
    if users_dir.is_dir():
        for owner in sorted(users_dir.iterdir()):
            ws_dir = owner / "Workspaces" / workspace_arg
            if (ws_dir / "workspace.json").is_file():
                return ws_dir.resolve()
            if (owner / "Workspaces").is_dir():
                for child in sorted((owner / "Workspaces").iterdir()):
                    manifest = _read_json(child / "workspace.json")
                    if manifest.get("id") == workspace_arg or str(
                        manifest.get("name") or ""
                    ).casefold() == workspace_arg.casefold():
                        return child.resolve()
    raise FileNotFoundError(f"Workspace not found: {workspace_arg}")


def _latest_document_run(workspace_root: Path) -> str:
    runs_dir = workspace_root / "AgentRuns"
    if not runs_dir.is_dir():
        raise FileNotFoundError(f"No AgentRuns directory under {workspace_root}")
    candidates: list[tuple[str, str]] = []
    for child in sorted(runs_dir.iterdir()):
        run = _read_json(child / "run.json")
        if not run:
            continue
        workflow_def = str((run.get("workflow") or {}).get("definition") or "")
        if workflow_def == "documents_workflow_v1" or any(
            str(stage.get("capability") or "").startswith("documents.")
            for stage in (run.get("workflow") or {}).get("stages") or []
        ):
            candidates.append((str(run.get("created") or child.name), child.name))
    if not candidates:
        raise FileNotFoundError(f"No document-analysis run found under {runs_dir}")
    candidates.sort()
    return candidates[-1][1]


def _doc_names_from_run(run: dict[str, Any]) -> dict[str, str]:
    names: dict[str, str] = {}
    for entry in run.get("context_reads") or []:
        for doc in entry.get("documents") or []:
            doc_id = str(doc.get("document_id") or "")
            name = str(doc.get("name") or "")
            if doc_id and name:
                names[doc_id] = name
    return names


def _collect_doc_ids(run: dict[str, Any], status_entries: dict[str, Any]) -> list[str]:
    ordered: list[str] = []

    def _add(doc_id: str) -> None:
        if doc_id and doc_id not in ordered:
            ordered.append(doc_id)

    for artifact in run.get("artifacts") or []:
        if artifact.get("kind") == "document_analysis":
            _add(str(artifact.get("id") or ""))
    for stage in (run.get("workflow") or {}).get("stages") or []:
        for unit in stage.get("units") or []:
            for ref in unit.get("parent_refs") or []:
                if isinstance(ref, str) and ref.startswith("document:"):
                    _add(ref.split(":", 1)[1])
    for doc_id in sorted(status_entries):
        _add(str(doc_id))
    return ordered


def _reduction_manifest_path(
    run_dir: Path, run: dict[str, Any], doc_id: str
) -> Path | None:
    for stage in (run.get("workflow") or {}).get("stages") or []:
        if stage.get("capability") != "documents.analysis_generated":
            continue
        for unit in stage.get("units") or []:
            if unit.get("id") == f"document_analysis:{doc_id}":
                rel = (unit.get("context_manifest") or {}).get("path")
                if rel:
                    candidate = run_dir / rel
                    if candidate.is_file():
                        return candidate
    fallback = run_dir / "contexts" / f"{quote(f'document_analysis:{doc_id}', safe='')}.json"
    return fallback if fallback.is_file() else None


def _generated_analysis(
    workspace_root: Path, run: dict[str, Any], doc_id: str
) -> dict[str, Any]:
    analysis_id = ""
    for artifact in run.get("artifacts") or []:
        if artifact.get("kind") == "document_analysis" and artifact.get("id") == doc_id:
            analysis_id = str(artifact.get("semantic_id") or "")
            break
    if not analysis_id:
        index = _read_json(
            workspace_root / "Documents" / ".analysis" / doc_id / "index.json"
        )
        analysis_id = str(
            index.get("candidate_analysis_id") or index.get("active_analysis_id") or ""
        )
    if not analysis_id:
        return {}
    return _read_json(
        workspace_root
        / "Documents"
        / ".analysis"
        / doc_id
        / "generated"
        / f"{analysis_id}.json"
    )


def _per_doc_unit_counts(run: dict[str, Any], doc_id: str) -> dict[str, int]:
    counts = {"map_calls": 0, "group_merge_calls": 0, "reduce_calls": 0, "vision_calls": 0}
    for stage in (run.get("workflow") or {}).get("stages") or []:
        for unit in stage.get("units") or []:
            parents = unit.get("parent_refs") or []
            if f"document:{doc_id}" not in parents:
                continue
            attempts = int(unit.get("attempts") or 0)
            status = str(unit.get("status") or "")
            kind = str(unit.get("kind") or "")
            ran = attempts > 0 and status not in {"skipped", "awaiting_confirmation"}
            # A reduction unit that committed partial coverage ends in
            # awaiting_confirmation after running its model call.
            if kind == "document_analysis_reduction" and unit.get("proposal_sidecar"):
                ran = True
            if not ran:
                continue
            if kind in {"document_chunk_analysis", "document_structured_analysis"}:
                counts["map_calls"] += attempts
            elif kind == "document_visual_page_analysis":
                counts["vision_calls"] += attempts
            elif kind == "document_analysis_group_merge":
                counts["group_merge_calls"] += attempts
            elif kind == "document_analysis_reduction":
                counts["reduce_calls"] += attempts
    return counts


def build_report(workspace_root: Path, run_id: str) -> dict[str, Any]:
    run_dir = workspace_root / "AgentRuns" / run_id
    run = _read_json(run_dir / "run.json")
    if not run:
        raise FileNotFoundError(f"Run record not found: {run_dir / 'run.json'}")

    status_catalog = _read_json(workspace_root / "Documents" / ".status.json")
    status_entries = status_catalog.get("entries") or {}
    usage = run.get("usage") or {}
    calls_by_worker = usage.get("model_calls_by_worker") or {}
    names = _doc_names_from_run(run)
    doc_ids = _collect_doc_ids(run, status_entries)

    documents_report: list[dict[str, Any]] = []
    for doc_id in doc_ids:
        extracted = _read_json(
            workspace_root / "Documents" / ".extracted" / f"{doc_id}.json"
        )
        pages = extracted.get("pages") or []
        text_pages = [
            int(p["page"])
            for p in pages
            if str(p.get("text") or "").strip()
            and not p.get("image_only")
            and not p.get("no_usable_text_no_image")
        ]
        image_only_pages = [int(p["page"]) for p in pages if p.get("image_only")]

        analysis = _generated_analysis(workspace_root, run, doc_id)
        coverage = analysis.get("coverage") or {}
        citations = analysis.get("citations") or []
        cited_pages = sorted({int(c["page"]) for c in citations if c.get("page") is not None})
        distinct_ids = len({str(c.get("id") or "") for c in citations if c.get("id")})

        # Lineage-derived pages (Phase 1.7+) when present; otherwise cited pages.
        lineage_pages = coverage.get("lineage_pages")
        if isinstance(lineage_pages, list):
            reached_pages = sorted({int(p) for p in lineage_pages})
            reached_source = "lineage"
        else:
            reached_pages = cited_pages
            reached_source = "citations"

        manifest_path = _reduction_manifest_path(run_dir, run, doc_id)
        manifest = _read_json(manifest_path) if manifest_path else {}
        selected_chunks = [
            item
            for item in manifest.get("selections") or []
            if item.get("source_id") == "chunk_analyses"
        ]
        omitted_chunks = [
            item
            for item in manifest.get("omissions") or []
            if item.get("source_id") == "chunk_analyses"
        ]

        omissions = [
            {"page": int(item["page"]), "reason": str(item.get("reason") or "unknown")}
            for item in coverage.get("omissions") or []
            if item.get("page") is not None
        ]
        unit_counts = _per_doc_unit_counts(run, doc_id)
        status_entry = status_entries.get(doc_id) or {}

        documents_report.append(
            {
                "document_id": doc_id,
                "name": names.get(doc_id) or doc_id,
                "total_pages": len(pages),
                "pages_with_text": len(text_pages),
                "image_only_pages": image_only_pages,
                "reached_pages": reached_pages,
                "reached_page_count": len(reached_pages),
                "reached_source": reached_source,
                "coverage_state": coverage.get("state"),
                "omitted_pages": [int(p) for p in coverage.get("omitted_pages") or []],
                "omissions": omissions,
                "chunks_selected_for_reduction": len(selected_chunks),
                "chunks_omitted_for_reduction": len(omitted_chunks),
                "citations_total": len(citations),
                "citations_distinct_ids": distinct_ids,
                "map_calls": unit_counts["map_calls"],
                "merge_calls": unit_counts["group_merge_calls"] + unit_counts["reduce_calls"],
                "group_merge_calls": unit_counts["group_merge_calls"],
                "reduce_calls": unit_counts["reduce_calls"],
                "vision_calls": unit_counts["vision_calls"],
                "search_index_state": status_entry.get("search_index_state"),
            }
        )

    merge_worker_calls = int(calls_by_worker.get("agent:document_analysis_reduce") or 0) + int(
        calls_by_worker.get("agent:document_analysis_group_merge") or 0
    )
    return {
        "workspace_root": str(workspace_root),
        "run_id": run_id,
        "status": run.get("status"),
        "wall_seconds": _elapsed_seconds(run.get("started"), run.get("finished")),
        "total_calls": int(usage.get("llm_turns") or 0),
        "map_calls": int(calls_by_worker.get("agent:document_analysis_map") or 0),
        "merge_calls": merge_worker_calls,
        "vision_calls": int(calls_by_worker.get("agent:document_analysis_visual_map") or 0),
        "calls_by_worker": dict(calls_by_worker),
        "prompt_tokens": int(usage.get("prompt_tokens") or 0),
        "completion_tokens": int(usage.get("completion_tokens") or 0),
        "documents": documents_report,
    }


def format_report(report: dict[str, Any]) -> str:
    lines = [
        f"Run: {report['run_id']} ({report['status']})",
        f"Wall time: {report['wall_seconds']} s | Total calls: {report['total_calls']} "
        f"(map={report['map_calls']}, merge={report['merge_calls']}, vision={report['vision_calls']})",
        f"Tokens: prompt={report['prompt_tokens']:,}, completion={report['completion_tokens']:,}",
        "",
    ]
    for doc in report["documents"]:
        omissions_text = (
            ", ".join(f"p{o['page']}({o['reason']})" for o in doc["omissions"])
            or "none"
        )
        lines.append(
            f"- {doc['name']} [{doc['document_id']}]: "
            f"text_pages={doc['pages_with_text']}/{doc['total_pages']}, "
            f"reached={doc['reached_page_count']} ({doc['reached_source']}), "
            f"reducer_chunks={doc['chunks_selected_for_reduction']}/"
            f"{doc['chunks_selected_for_reduction'] + doc['chunks_omitted_for_reduction']}, "
            f"coverage={doc['coverage_state']}, "
            f"omissions=[{omissions_text}], "
            f"citations={doc['citations_distinct_ids']}/{doc['citations_total']} distinct, "
            f"calls(map={doc['map_calls']}, merge={doc['merge_calls']}, vision={doc['vision_calls']}), "
            f"search={doc['search_index_state']}"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Measure a document-analysis run.")
    parser.add_argument("workspace", help="Workspace path, directory name, uid, or display name.")
    parser.add_argument("--run", dest="run_id", default="", help="Run ID (defaults to latest document run).")
    parser.add_argument("--json", action="store_true", help="Emit JSON instead of text.")
    args = parser.parse_args(argv)

    workspace_root = _resolve_workspace_root(args.workspace)
    run_id = args.run_id or _latest_document_run(workspace_root)
    report = build_report(workspace_root, run_id)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(format_report(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
