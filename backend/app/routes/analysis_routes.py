"""Analysis endpoints: schema/preview/profile, explore queries, analytics tests.

Everything is stateless — each request loads the frame through the loader
cache and computes fresh. Excel exports re-run the same computation and
stream the workbook; nothing is parked on disk server-side.
"""

from __future__ import annotations

import io
import re

import polars as pl
from fastapi import APIRouter, Body, Query
from fastapi.responses import StreamingResponse

from .. import analytics, column_coverage, explore, profiler, projection_cache, workspaces

WORKSPACE_KIND = workspaces.DEFAULT_WORKSPACE_KIND
router = APIRouter(prefix="/api", tags=["analysis"])


def _ws(workspace_id: str):
    return workspaces.load_workspace(workspace_id, expected_kind=WORKSPACE_KIND)


def _frame(workspace_id: str, table_name: str) -> pl.DataFrame:
    return _ws(workspace_id).get_frame(table_name)


def excel_response(df: pl.DataFrame, filename: str) -> StreamingResponse:
    buffer = io.BytesIO()
    df.write_excel(buffer)
    buffer.seek(0)
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", filename) or "export.xlsx"
    return StreamingResponse(
        buffer,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{safe}"'},
    )


# ------------------------------------------------------------------ metadata
@router.get("/workspaces/{workspace_id}/tables/{table_name}/schema")
def table_schema(workspace_id: str, table_name: str):
    df = _frame(workspace_id, table_name)
    return {"rows": df.height, "columns": profiler.schema_payload(df)}


@router.get("/workspaces/{workspace_id}/tables/{table_name}/preview")
def table_preview(workspace_id: str, table_name: str, rows: int = 100):
    df = _frame(workspace_id, table_name)
    return {"total_rows": df.height, **explore.frame_payload(df, min(rows, 500))}


def _coverage(ws):
    return projection_cache.cached(
        ws.root, "table_coverage", lambda: column_coverage.coverage_by_table(ws)
    )


@router.get("/workspaces/{workspace_id}/table-facts")
def table_facts(
    workspace_id: str,
    table: list[str] = Query(default=[], max_length=8),
    coverage: bool = True,
):
    """One background batch. Coverage is computed across all files in one pass."""
    ws = _ws(workspace_id)
    names = set(ws.table_names())
    profiles = {}
    unavailable = []
    for name in dict.fromkeys(table):
        if name not in names:
            unavailable.append(name)
            continue
        try:
            profiles[name] = ws.get_profile(name)
        except (workspaces.WorkspaceError, OSError, ValueError, pl.exceptions.PolarsError):
            # A broken file or join must not hide the other tables' results.
            unavailable.append(name)
    return {
        "profiles": profiles,
        "unavailable": unavailable,
        "coverage": _coverage(ws) if coverage else {},
    }


@router.get("/workspaces/{workspace_id}/tables/{table_name}/coverage")
def table_coverage(workspace_id: str, table_name: str):
    """Which data test, if any, evaluates each column of this table."""
    everything = _coverage(_ws(workspace_id))
    columns = everything.get(table_name)
    if columns is None:
        raise workspaces.WorkspaceError(f"Table '{table_name}' could not be read.")
    return {"table": table_name, "columns": columns}


@router.get("/workspaces/{workspace_id}/tables/{table_name}/profile")
def table_profile(workspace_id: str, table_name: str):
    return _ws(workspace_id).get_profile(table_name)


# ------------------------------------------------------------------- explore
@router.get("/explore/meta")
def explore_meta():
    return {
        "filter_ops": [
            {"value": op, "label": label} for op, label in explore.FILTER_OPS.items()
        ],
        "agg_funcs": list(explore.AGG_FUNCS),
    }


@router.post("/workspaces/{workspace_id}/tables/{table_name}/query")
def run_query(workspace_id: str, table_name: str, spec: dict = Body(...)):
    return explore.run_query(_frame(workspace_id, table_name), spec)


@router.post("/workspaces/{workspace_id}/tables/{table_name}/query/export")
def export_query(workspace_id: str, table_name: str, spec: dict = Body(...)):
    result, _ = explore.run_query_full(_frame(workspace_id, table_name), spec)
    return excel_response(result, f"{table_name}_query.xlsx")


# ----------------------------------------------------------------- analytics
@router.get("/analytics")
def analytics_registry():
    return analytics.registry_payload()


@router.post("/workspaces/{workspace_id}/tables/{table_name}/analytics/{test_id}")
def run_analytics(
    workspace_id: str, table_name: str, test_id: str, params: dict = Body(default={})
):
    ws = _ws(workspace_id)
    result = analytics.run_test(ws.get_frame(table_name), test_id, params, source=ws.frame_source())
    return result.payload()


@router.post("/workspaces/{workspace_id}/tables/{table_name}/analytics/{test_id}/export")
def export_analytics(
    workspace_id: str, table_name: str, test_id: str, params: dict = Body(default={})
):
    ws = _ws(workspace_id)
    result = analytics.run_test(ws.get_frame(table_name), test_id, params, source=ws.frame_source())
    frame = result.export_frame()
    if frame is None:
        frame = pl.DataFrame({"stat": [s["label"] for s in result.stats],
                              "value": [s["value"] for s in result.stats]})
    return excel_response(frame, f"{table_name}_{test_id}.xlsx")
