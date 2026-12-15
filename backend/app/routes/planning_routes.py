"""Planning, template, and RCM-central endpoints."""

from __future__ import annotations

import io
import re
from typing import Literal

import polars as pl
from fastapi import APIRouter, Body, File, Query, UploadFile
from fastapi.responses import PlainTextResponse, StreamingResponse

from .. import (
    criteria,
    analysis_memos,
    apm_analytics,
    data_tests,
    doc_tests,
    findings,
    planning_cycle_graph,
    projection_cache,
    rcm_execution,
    rcm_files,
    templates_store,
    uploads,
    workspaces,
    working_papers,
)

WORKSPACE_KIND = workspaces.DEFAULT_WORKSPACE_KIND
router = APIRouter(prefix="/api/workspaces/{workspace_id}", tags=["planning"])


def _ws(workspace_id: str):
    return workspaces.load_workspace(workspace_id, expected_kind=WORKSPACE_KIND)


def _safe_filename(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", name) or "export"


@router.get("/templates/{name}")
def get_template(workspace_id: str, name: str):
    return templates_store.get_template(_ws(workspace_id), name)


@router.put("/templates/{name}")
def put_template(workspace_id: str, name: str, payload: dict = Body(...)):
    return templates_store.put_template(
        _ws(workspace_id), name, payload.get("markdown"), bool(payload.get("reset"))
    )


def _planning(ws) -> dict:
    """The planning record, plus the identity of the memorandum in it.

    The cycle and the matrix each record the ``apm_sha1`` they were derived
    from, and the APM page has to say whether they are still derived from what
    the memorandum says now. That is a string comparison the page can make, but
    only if it is given both strings — the hash is computed here rather than in
    the browser because ``planning_apm_sha1`` decides what the identity covers.
    """
    memos = analysis_memos.written(ws)
    return {
        **ws.planning,
        "apm_sha1": workspaces.planning_apm_sha1(ws),
        # Whether the data-analytics section is the analysis memos', and still
        # the current memos': ``none`` (written prose), ``current``, ``stale``
        # (a memo was rewritten or added since) or ``orphaned`` (no memo left).
        "apm_analytics": {
            "state": apm_analytics.state(
                str(ws.planning.get("apm_markdown") or ""), analysis_memos.splice_inputs(ws)
            ),
            "memo_generated_at": max(
                (str(memo.get("generated_at") or "") for memo in memos), default=None
            ) or None,
            "memos": [
                {"id": memo.get("id"), "title": memo.get("title"), "generated_at": memo.get("generated_at")}
                for memo in memos
            ],
        },
    }


@router.get("/planning")
def get_planning(
    workspace_id: str, view: Literal["full", "memo", "matrix", "tests"] = "full"
):
    ws = _ws(workspace_id)
    if view == "memo":
        # No execution state is displayed on the memorandum or setup screens.
        return {
            "planning": _planning(ws),
            "rcm": [{"process": row.get("process")} for row in ws.rcm],
        }

    def draw() -> dict:
        # The rollup and the document-test listing below independently resolve
        # the same tests, and cycle-vouching materialization underneath them
        # re-reads the whole evidence corpus per test. Nothing in this handler
        # writes, so a single cache scope lets the second and third pass reuse
        # the first.
        with doc_tests.request_cache_scope():
            # Present current derived statuses without mutating workspace.json.
            rcm_execution.rollup(ws, persist=False)
            return {
                "planning": _planning(ws), "rcm": ws.rcm, "procedures": ws.work_program,
                "data_tests": ws.data_tests,
                "observations": [criteria.project_observation(item) for item in ws.observations],
                "document_tests": doc_tests.list_tests(ws),
                "findings": [criteria.project_finding(item) for item in ws.findings],
                "finding_rollups": findings.rollups(ws),
                # Which rows have a paper, so the matrix can open one directly.
                "working_papers": working_papers.rcm_paper_index(ws),
            }

    # A pure function of the workspace's files, and the largest read the
    # planning surface makes: kept between requests until any of them changes.
    data = projection_cache.cached(ws.root, "planning", draw)
    if view == "full":
        return data
    # Slice the shared projection without changing it. The test tabs already
    # fetch their own registers and the matrix only links to those tests.
    common = {key: data[key] for key in ("planning", "rcm", "observations")}
    if view == "tests":
        return {**common, "findings": data["findings"]}
    return {
        **common,
        "finding_rollups": data["finding_rollups"],
        "working_papers": data.get("working_papers", {}),
        "data_tests": [
            {key: item.get(key) for key in ("id", "title", "rcm_id", "exception_count")}
            for item in data["data_tests"]
        ],
        "document_tests": [
            {key: item.get(key) for key in ("id", "title", "status", "rcm_id", "rcm_refs")}
            for item in data["document_tests"]
        ],
    }


@router.patch("/planning")
def patch_planning(workspace_id: str, payload: dict = Body(...)):
    ws = _ws(workspace_id)
    ws.update_planning(payload)
    return _planning(ws)


@router.get("/planning/risk-extract")
def get_risk_extract(workspace_id: str):
    """Return the read-only risk assessment extract for an audit started from a plan (§4.7)."""
    from ..audit_plan import engagements as plan_engagements

    ws = _ws(workspace_id)
    return plan_engagements.get_risk_extract_status(ws)


@router.post("/planning/risk-extract/refresh")
def refresh_risk_extract(workspace_id: str):
    """Explicitly refresh the audit workspace's risk assessment extract from its source plan (§4.7)."""
    from ..audit_plan import engagements as plan_engagements

    ws = _ws(workspace_id)
    return plan_engagements.refresh_risk_extract(ws)


@router.get("/planning/cycle/graph")
def get_cycle_graph(workspace_id: str, matrix: str = Query(rcm_files.DEFAULT)):
    """The cycle drawn: one entry per step, and the edges between their fields.

    Read-only and derived — no model call, and nothing the page then has to
    infer. Cached on the workspace signature because it opens a frame per named
    population to state its size, which is the one expensive thing it does.
    """

    ws = _ws(workspace_id)
    matrix = str(matrix or "").strip() or rcm_files.DEFAULT
    if not rcm_files.exists(ws, matrix):
        raise workspaces.WorkspaceError(f"Risk and control matrix '{matrix}' was not found.")
    key = "planning_cycle_graph" if matrix == rcm_files.DEFAULT else f"planning_cycle_graph:{matrix}"
    return projection_cache.cached(
        ws.root, key, lambda: planning_cycle_graph.cycle_graph(ws, matrix)
    )


@router.get("/planning/apm/export")
def export_apm(workspace_id: str):
    ws = _ws(workspace_id)
    filename = _safe_filename(f"{ws.name}_APM.md")
    return PlainTextResponse(
        ws.planning.get("apm_markdown") or "",
        media_type="text/markdown",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/planning/apm/analytics")
def refresh_apm_analytics(workspace_id: str):
    """Take the memorandum's data-analytics section from the current memo.

    Asked for, never done behind the auditor: the section may have been edited
    by hand. Ownership is left alone — taking the memo's text is not authoring
    the memorandum — and every other line stays as it was.
    """
    ws = _ws(workspace_id)
    memos = analysis_memos.splice_inputs(ws)
    if not memos:
        raise workspaces.WorkspaceError("There is no analysis memo to take the section from.")
    current = str(ws.planning.get("apm_markdown") or "")
    if not current.strip():
        raise workspaces.WorkspaceError("There is no memorandum yet.")
    refreshed = apm_analytics.splice(current, memos)
    if refreshed == current and apm_analytics.state(current, memos) != "current":
        raise workspaces.WorkspaceError(
            f"The memorandum has no '{apm_analytics.SECTION}' section to take the memo into."
        )
    if refreshed != current:
        ws.update_planning({"apm_markdown": refreshed}, agent=True)
    return _planning(ws)


@router.post("/planning/apm/import")
async def import_apm(workspace_id: str, file: UploadFile = File(...)):
    ws = _ws(workspace_id)
    content = await uploads.read_upload(file)
    try:
        markdown = content.decode("utf-8")
    except UnicodeDecodeError as error:
        raise workspaces.WorkspaceError("The APM file must be UTF-8 text (Markdown).") from error
    return ws.update_planning({"apm_markdown": markdown})


@router.get("/rcm")
def list_rcm(workspace_id: str, file: str | None = Query(None)):
    """The matrix's rows: every matrix's, or one's (``file`` = its id)."""
    ws = _ws(workspace_id)
    return {"items": rcm_files.rows(ws, file) if file else ws.rcm}


# -- the engagement's matrices (framework 4f) ---------------------------------
@router.get("/rcm/files")
def list_rcm_files(workspace_id: str):
    return {"items": rcm_files.instances(_ws(workspace_id))}


@router.post("/rcm/files")
def create_rcm_file(workspace_id: str, payload: dict = Body(...)):
    return rcm_files.create(
        _ws(workspace_id),
        title=payload.get("title"),
        description=payload.get("description") or "",
        drafted=bool(payload.get("drafted")),
        scope=payload.get("scope"),
    )


@router.patch("/rcm/files/{matrix_id}")
def update_rcm_file(workspace_id: str, matrix_id: str, payload: dict = Body(...)):
    return rcm_files.update(
        _ws(workspace_id),
        matrix_id,
        title=payload.get("title"),
        description=payload.get("description"),
        drafted=None if "drafted" not in payload else bool(payload.get("drafted")),
        scope=None if "scope" not in payload else (payload.get("scope") or {}),
    )


@router.delete("/rcm/files/{matrix_id}")
def delete_rcm_file(workspace_id: str, matrix_id: str):
    rcm_files.delete(_ws(workspace_id), matrix_id)
    return {"ok": True}


@router.put("/rcm/files/{matrix_id}/cycle")
def put_rcm_file_cycle(workspace_id: str, matrix_id: str, payload: dict = Body(...)):
    """The steps of a matrix other than the default; the default's cycle is
    designed with its rules on the cycle page."""
    return rcm_files.set_cycle(_ws(workspace_id), matrix_id, payload)


@router.post("/rcm/files/{matrix_id}/rows")
def move_rcm_rows(workspace_id: str, matrix_id: str, payload: dict = Body(...)):
    """Move rows into this matrix; each keeps its id, tests and findings."""
    ws = _ws(workspace_id)
    moved = rcm_files.move(ws, list(payload.get("row_ids") or []), matrix_id)
    return {"moved": [row["id"] for row in moved], "items": rcm_files.instances(ws)}


@router.post("/rcm")
def add_rcm(workspace_id: str, payload: dict = Body(...)):
    return _ws(workspace_id).add_rcm(payload)


@router.patch("/rcm/{row_id}")
def patch_rcm(workspace_id: str, row_id: str, payload: dict = Body(...)):
    return _ws(workspace_id).update_rcm(row_id, payload)


@router.delete("/rcm/{row_id}")
def delete_rcm(workspace_id: str, row_id: str):
    ws = _ws(workspace_id)
    ws.remove_rcm(row_id)
    return {"ok": True}


@router.get("/rcm/export")
def export_rcm(workspace_id: str, file: str | None = Query(None)):
    ws = _ws(workspace_id)
    rows = ws.export_rcm_rows()
    if file:
        held = {row["id"] for row in rcm_files.rows(ws, file)}
        rows = [row for row in rows if row["id"] in held]
    columns = ("id", *workspaces.RCM_IMPORT_FIELDS)
    schema = {column: pl.Utf8 for column in columns}
    df = pl.DataFrame(rows, schema=schema) if rows else pl.DataFrame(schema=schema)
    buffer = io.BytesIO()
    df.write_excel(buffer)
    buffer.seek(0)
    title = rcm_files.title_of(ws, file) if file and file != rcm_files.DEFAULT else "RCM"
    filename = _safe_filename(f"{ws.name}_{title}.xlsx")
    return StreamingResponse(
        buffer,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/rcm/import")
async def import_rcm(
    workspace_id: str, file: UploadFile = File(...), matrix: str | None = Query(None)
):
    """Re-import an export (rows matched by id, none added), or, naming a
    ``matrix``, bring a workbook's rows into it: known ids updated, the rest
    added there."""
    ws = _ws(workspace_id)
    content = await uploads.read_upload(file)
    suffix = (file.filename or "").lower()
    buffer = io.BytesIO(content)
    if suffix.endswith(".csv"):
        df = pl.read_csv(buffer)
    elif suffix.endswith(".tsv"):
        df = pl.read_csv(buffer, separator="\t")
    else:
        df = pl.read_excel(buffer)
    if matrix:
        if "risk" not in df.columns:
            raise workspaces.WorkspaceError("The workbook needs a 'risk' column.")
        result = rcm_files.import_rows(ws, matrix, df.to_dicts())
        return {**result, "rcm": ws.rcm}
    if "id" not in df.columns:
        raise workspaces.WorkspaceError("The import file must include the 'id' column from the export.")
    result = ws.import_rcm(df.to_dicts())
    return {**result, "rcm": ws.rcm}


@router.get("/rcm/coverage")
def get_rcm_coverage(workspace_id: str):
    with doc_tests.request_cache_scope():
        return projection_cache.cached_for_workspace(
            _ws(workspace_id), "rcm_coverage", rcm_execution.coverage
        )


@router.post("/rcm/rollup")
def rollup_rcm(workspace_id: str):
    return rcm_execution.rollup(_ws(workspace_id))


@router.post("/rcm/conclude-ready")
def conclude_ready_rcm_tests(workspace_id: str, payload: dict = Body(default={})):
    """Conclude or adopt AI conclusions on ready Data and Document Tests, then roll up."""
    ws = _ws(workspace_id)
    mode = str(payload.get("mode") or "all_ready")
    data_result = data_tests.conclude_batch(ws, mode=mode, run_rollup=False)
    doc_result = doc_tests.conclude_batch(ws, mode=mode, run_rollup=False)
    rolled = rcm_execution.rollup(ws)
    return {
        "mode": mode,
        "data_tests": data_result,
        "doc_tests": doc_result,
        "count": int(data_result["count"]) + int(doc_result["count"]),
        "skipped": int(data_result["skipped"]) + int(doc_result["skipped"]),
        "rollup": rolled,
    }


@router.get("/rcm/completion")
def get_rcm_completion(workspace_id: str):
    with doc_tests.request_cache_scope():
        return projection_cache.cached_for_workspace(
            _ws(workspace_id), "rcm_completion", rcm_execution.completion
        )


@router.get("/rcm/{row_id}/working-paper")
def get_rcm_working_paper(workspace_id: str, row_id: str):
    return working_papers.render_rcm(_ws(workspace_id), row_id)


@router.post("/rcm/{row_id}/working-paper")
def generate_rcm_working_paper(workspace_id: str, row_id: str):
    return working_papers.generate_rcm(_ws(workspace_id), row_id)


@router.get("/observations")
def list_observations(workspace_id: str):
    return {"items": [criteria.project_observation(item) for item in _ws(workspace_id).observations]}


@router.get("/procedures")
def list_procedures(workspace_id: str):
    return {"items": _ws(workspace_id).work_program}


@router.post("/procedures")
def add_procedure(workspace_id: str, payload: dict = Body(...)):
    raise workspaces.WorkspaceError(
        "Legacy procedure APIs are read-only; add a Document or Data Test linked to the RCM row instead."
    )


@router.patch("/procedures/{procedure_id}")
def patch_procedure(workspace_id: str, procedure_id: str, payload: dict = Body(...)):
    raise workspaces.WorkspaceError(
        "Legacy procedure APIs are read-only; edit the RCM-linked test instead."
    )


@router.delete("/procedures/{procedure_id}")
def delete_procedure(workspace_id: str, procedure_id: str):
    raise workspaces.WorkspaceError(
        "Legacy procedure APIs are read-only during the migration window."
    )
