"""Read-only Annual Audit Plan & Risk Assessment tools shared by the Ask
coordinator (:mod:`app.assistant`) and the steering loop
(:mod:`app.agent.agent_loop`).

Every function here is strictly read-only, bounded, and scoped to
``audit_plan`` workspaces.
"""

from __future__ import annotations

from typing import Any

from ..workspaces import AUDIT_PLAN_WORKSPACE_KIND, Workspace, WorkspaceError
from . import methodology as meth_mod, store as plan_store

MAX_LIST_UNITS = 100
MAX_LIST_CHANGES = 100
# Bounds on the reads that return a whole collection. Each capped list reports
# its total beside it, so a truncated list reads as a narrowing instruction
# rather than as everything there is.
MAX_DRIVERS = 40
MAX_UNIT_HISTORY = 20
MAX_UNIT_CHANGES = 20
MAX_DASHBOARD_LINES = 60
MAX_LINE_OCCURRENCES = 12
MAX_DASHBOARD_ROWS = 25

PLAN_READ_TOOL_NAMES: tuple[str, ...] = (
    "get_plan_methodology",
    "get_assessment_summary",
    "list_plan_units",
    "get_unit_details",
    "list_top_down_drivers",
    "get_plan_dashboard",
    "list_plan_changes",
)

PLAN_TOOL_LABELS: dict[str, str] = {
    "get_plan_methodology": "Reading risk methodology",
    "get_assessment_summary": "Reading assessment summary",
    "list_plan_units": "Listing auditable units",
    "get_unit_details": "Reading unit details",
    "list_top_down_drivers": "Reading top-down drivers",
    "get_plan_dashboard": "Reading plan dashboard",
    "list_plan_changes": "Reading change log",
}


def _tool(name: str, description: str, properties: dict, required: list[str] | None = None) -> dict:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                **({"required": required} if required else {}),
            },
        },
    }


PLAN_READ_TOOL_SCHEMAS: list[dict] = [
    _tool(
        "get_plan_methodology",
        "Read the workspace's risk assessment methodology: factor groups, factors with scoring guidance, score formula, rating bands or matrix, override rules, coverage cycles, scenarios, opinion scale, and plan line types.",
        {
            "version": {
                "type": "integer",
                "description": "Optional specific methodology version number; omit for the latest active version.",
            }
        },
    ),
    _tool(
        "get_assessment_summary",
        "Read summary statistics for an assessment year: lock status, methodology version, in-scope unit count, H/M/L rating counts, coverage counts, planned lines, drivers count, and coverage scenario comparisons.",
        {
            "year": {
                "type": "integer",
                "description": "Assessment year (e.g. 2026). Omit to use the latest year.",
            }
        },
    ),
    _tool(
        "list_plan_units",
        "List auditable units in an assessment year with their computed group totals, composite score, rating, override, last audit, due flag, and coverage status. Filter by business group, rating, coverage, due/changed flags, or search text.",
        {
            "year": {"type": "integer", "description": "Assessment year; omit for latest."},
            "business_group": {"type": "string", "description": "Filter by business group (case-insensitive substring)."},
            "rating": {"type": "string", "description": "Filter by final rating id (e.g. H, M, L)."},
            "coverage": {
                "type": "string",
                "enum": ["planned", "covered_last_year", "subsequent", "out_of_scope"],
                "description": "Filter by coverage status.",
            },
            "due_only": {"type": "boolean", "description": "If true, return only units currently due."},
            "changed_only": {"type": "boolean", "description": "If true, return only units edited since carry-forward/import."},
            "search": {"type": "string", "description": "Search unit name, id, business group, or engagement."},
            "limit": {"type": "integer", "description": "Max units to return (default 60, max 100)."},
        },
    ),
    _tool(
        "get_unit_details",
        "Inspect one auditable unit in full: metadata, every factor score and note, rationale, override and justification, audit history, impacting top-down drivers, and recent change-log entries.",
        {
            "unit_id": {"type": "string", "description": "Unit ID or exact unit name."},
            "year": {"type": "integer", "description": "Assessment year; omit for latest."},
        },
        required=["unit_id"],
    ),
    _tool(
        "list_top_down_drivers",
        "List top-down risk drivers for an assessment year, including risk factors, IA assessment, indicators, impacted units, linked score changes, and source document IDs.",
        {
            "year": {"type": "integer", "description": "Assessment year; omit for latest."},
        },
    ),
    _tool(
        "get_plan_dashboard",
        "Read the Plan Dashboard for an assessment year: headline execution status counts, progress by risk rating, mix by origin/type, business-group heat list, approved baseline vs current amendments, completed engagement ratings vs risk ratings, deferrals, and the plan lines (with linked audit status and frequency occurrences). Long lists are capped and report their totals; pass line_id to read one line with all its occurrences.",
        {
            "year": {"type": "integer", "description": "Assessment year; omit for latest."},
            "line_id": {"type": "string", "description": "Optional: read only this plan line, with every occurrence."},
        },
    ),
    _tool(
        "list_plan_changes",
        "Read the assessment's structured change log, optionally filtered by source (import, carried_forward, person, model) or entity_id.",
        {
            "year": {"type": "integer", "description": "Assessment year; omit for latest."},
            "source": {
                "type": "string",
                "enum": ["import", "carried_forward", "person", "model"],
                "description": "Optional filter by change source.",
            },
            "entity_id": {"type": "string", "description": "Optional filter by unit, driver, or plan line ID."},
            "limit": {"type": "integer", "description": "Max entries to return (default 40, max 100)."},
        },
    ),
]


def _require_plan_ws(workspace: Workspace) -> None:
    if getattr(workspace, "kind", "audit") != AUDIT_PLAN_WORKSPACE_KIND:
        raise WorkspaceError("Annual audit plan tools are only available in audit_plan workspaces.")


def _int_param(params: dict, key: str, default: int | None = None) -> int | None:
    raw = params.get(key)
    if raw is None or str(raw).strip() == "":
        return default
    try:
        return int(raw)
    except (TypeError, ValueError):
        raise WorkspaceError(f"{key} must be a whole number, not {raw!r}.") from None


def _capped(items: list, limit: int) -> tuple[list, dict]:
    """The first ``limit`` items and how many there were."""
    return items[:limit], {"total": len(items), "truncated": len(items) > limit}


def _resolve_year(workspace: Workspace, year: Any = None) -> int:
    if year is not None and str(year).strip() != "":
        return plan_store._validate_year(year)
    years = plan_store.list_years(workspace)
    if not years:
        raise WorkspaceError("No assessment year exists yet in this audit plan workspace.")
    return years[0]


def plan_workspace_manifest(workspace: Workspace) -> dict:
    """Content-light opening manifest for an ``audit_plan`` workspace."""
    _require_plan_ws(workspace)
    card = plan_store.workspace_card_summary(workspace)
    latest_year = card.get("latest_year")
    drivers_count = 0
    if latest_year is not None:
        try:
            raw = plan_store._load_raw(workspace, latest_year)
            drivers_count = len(raw.get("drivers") or [])
        except WorkspaceError:
            drivers_count = 0
    return {
        "workspace": {
            "id": workspace.id,
            "kind": workspace.kind,
            "name": workspace.name,
            "description": workspace.description,
            "revision": workspace.revision,
        },
        "available_domains": ["audit_plan", "documents", "agent_runs"],
        "plan": {
            "has_methodology": bool(card.get("has_methodology")),
            "methodology_version": card.get("methodology_version"),
            "years": list(card.get("years") or []),
            "latest_year": latest_year,
            "locked": bool(card.get("locked")),
            "in_scope_units": int(card.get("in_scope_units") or 0),
            "rating_counts": dict(card.get("rating_counts") or {}),
            "planned_lines": int(card.get("planned_lines") or 0),
            "completed_lines": int(card.get("completed_lines") or 0),
            "overdue_occurrences": int(card.get("overdue_occurrences") or 0),
            "drivers_count": drivers_count,
        },
        "document_count": len(workspace.documents),
        "documents": [
            {
                "id": d.get("id"),
                "title": d.get("title") or d.get("source_filename") or d.get("id"),
                "category": d.get("category") or "",
            }
            for d in workspace.documents[:20]
        ],
    }


def dispatch_plan_read(workspace: Workspace, name: str, args: dict | None = None) -> dict:
    """Execute one read-only plan tool and return a bounded JSON-safe dict."""
    _require_plan_ws(workspace)
    params = dict(args or {})

    if name == "get_plan_methodology":
        version = _int_param(params, "version")
        meth = (
            meth_mod.load_methodology_version(workspace, version)
            if version is not None
            else meth_mod.load_methodology(workspace)
        )
        if meth is None:
            return {"has_methodology": False, "methodology": None, "versions": []}
        return {
            "has_methodology": True,
            "methodology": meth,
            "effective_weights": meth_mod.effective_weights(meth),
            "versions": meth_mod.list_methodology_versions(workspace),
        }

    if name == "get_assessment_summary":
        yr = _resolve_year(workspace, params.get("year"))
        assess = plan_store.get_assessment(workspace, yr)
        scenarios = plan_store.compare_assessment_scenarios(workspace, yr)
        return {
            "year": assess["year"],
            "as_of": assess["as_of"],
            "locked": assess["locked"],
            "locked_at": assess["locked_at"],
            "methodology_version": assess["methodology_version"],
            "latest_methodology_version": assess["latest_methodology_version"],
            "methodology_outdated": assess["methodology_outdated"],
            "carried_from_year": assess["carried_from_year"],
            "active_scenario_id": assess["active_scenario_id"],
            "cycle_years": assess["cycle_years"],
            "summary": assess["summary"],
            "drivers_count": len(assess["drivers"]),
            "amendments_count": len(assess["amendments"]),
            "has_approved_baseline": assess["approved_plan_snapshot"] is not None,
            "scenarios": scenarios,
            "years_available": plan_store.list_years(workspace),
        }

    if name == "list_plan_units":
        yr = _resolve_year(workspace, params.get("year"))
        assess = plan_store.get_assessment(workspace, yr)
        bg_filter = str(params.get("business_group") or "").strip().casefold()
        rating_filter = str(params.get("rating") or "").strip().casefold()
        cov_filter = str(params.get("coverage") or "").strip().casefold()
        due_only = bool(params.get("due_only"))
        changed_only = bool(params.get("changed_only"))
        search = str(params.get("search") or "").strip().casefold()
        limit = max(1, min(_int_param(params, "limit", 60) or 60, MAX_LIST_UNITS))

        changed_map = assess.get("changed_cells") or {}
        matched: list[dict] = []
        for u in assess["units"]:
            if bg_filter and bg_filter not in str(u.get("business_group") or "").casefold():
                continue
            if rating_filter and str(u.get("final_rating") or "").casefold() != rating_filter:
                continue
            if cov_filter and str(u.get("coverage") or "").casefold() != cov_filter:
                continue
            if due_only and not u.get("due"):
                continue
            if changed_only and not changed_map.get(u["id"]):
                continue
            if search:
                hay = " ".join(
                    str(u.get(k) or "") for k in ("id", "name", "business_group", "engagement")
                ).casefold()
                if search not in hay:
                    continue
            matched.append({
                "id": u["id"],
                "name": u["name"],
                "business_group": u.get("business_group") or "",
                "engagement": u.get("engagement") or "",
                "in_scope": bool(u.get("in_scope", True)),
                "group_totals": u.get("group_totals") or {},
                "score": u.get("score"),
                "computed_rating": u.get("computed_rating"),
                "override": u.get("override"),
                "final_rating": u.get("final_rating"),
                "last_audit_year": u.get("last_audit_year"),
                "last_audit_opinion": u.get("last_audit_opinion"),
                "due": bool(u.get("due")),
                "deferred": bool(u.get("deferred")),
                "coverage": u.get("coverage"),
                "changed": bool(changed_map.get(u["id"])),
            })

        return {
            "year": yr,
            "total": len(matched),
            "returned": min(len(matched), limit),
            "truncated": len(matched) > limit,
            "units": matched[:limit],
        }

    if name == "get_unit_details":
        yr = _resolve_year(workspace, params.get("year"))
        needle = str(params.get("unit_id") or "").strip()
        if not needle:
            raise WorkspaceError("unit_id is required.")
        assess = plan_store.get_assessment(workspace, yr)
        unit = next((u for u in assess["units"] if str(u["id"]) == needle), None)
        if unit is None:
            unit = next(
                (u for u in assess["units"] if str(u.get("name") or "").casefold() == needle.casefold()),
                None,
            )
        if unit is None:
            raise WorkspaceError(f"Unit '{needle}' not found in assessment {yr}.")
        uid = unit["id"]
        history, history_count = _capped(
            sorted(
                (h for h in assess["history"] if str(h.get("unit_id")) == uid),
                key=lambda h: int(h.get("year") or 0),
                reverse=True,
            ),
            MAX_UNIT_HISTORY,
        )
        drivers = [
            {
                "id": d.get("id"),
                "area": d.get("area"),
                "risk_factors": d.get("risk_factors"),
                **next(
                    (
                        {"impact": imp.get("impact") or "", "direction": imp.get("direction") or ""}
                        for imp in (d.get("impacted_units") or [])
                        if str(imp.get("unit_id")) == uid
                    ),
                    {"impact": "", "direction": ""},
                ),
            }
            for d in assess["drivers"]
            if any(str(imp.get("unit_id")) == uid for imp in (d.get("impacted_units") or []))
        ]
        # Newest first, as list_changes returns them.
        recent_changes, changes_count = _capped(
            plan_store.list_changes(workspace, yr, entity_id=uid), MAX_UNIT_CHANGES
        )
        return {
            "year": yr,
            "unit": unit,
            "history": history,
            "history_count": history_count,
            "impacting_drivers": drivers,
            "recent_changes": recent_changes,
            "changes_count": changes_count,
        }

    if name == "list_top_down_drivers":
        yr = _resolve_year(workspace, params.get("year"))
        assess = plan_store.get_assessment(workspace, yr)
        drivers, count = _capped(list(assess["drivers"]), MAX_DRIVERS)
        return {"year": yr, **count, "drivers": drivers}

    if name == "get_plan_dashboard":
        from . import engagements

        yr = _resolve_year(workspace, params.get("year"))
        dash = engagements.get_dashboard(workspace, yr)
        line_filter = str(params.get("line_id") or "").strip()
        source_lines = [
            l for l in dash["plan_lines"] if not line_filter or str(l["id"]) == line_filter
        ]
        if line_filter and not source_lines:
            raise WorkspaceError(f"Plan line '{line_filter}' not found in {yr}.")
        # Compact lines keep every actionable field; the occurrences of a
        # frequency line are capped unless one line was asked for.
        occurrence_cap = None if line_filter else MAX_LINE_OCCURRENCES
        compact_lines = [
            {
                "id": l["id"],
                "origin": l["origin"],
                "title": l["title"],
                "type": l["type"],
                "rating": l["rating"],
                "unit_ids": l["unit_ids"],
                "unit_count": l["unit_count"],
                "business_groups": l["business_groups"],
                "execution_status": l["execution_status"],
                "linked_workspace_id": l.get("linked_workspace_id"),
                "linked_workspace_name": l.get("linked_workspace_name"),
                "audit_rating": l.get("audit_rating"),
                "frequency": l.get("frequency"),
                "progress_summary": l.get("progress_summary"),
                "occurrences_overdue": l.get("occurrences_overdue", 0),
                "occurrences": [
                    {
                        "id": o["id"],
                        "label": o["label"],
                        "due_date": o.get("due_date"),
                        "execution_status": o["execution_status"],
                        "overdue": o.get("overdue", False),
                        "linked_workspace_id": o.get("linked_workspace_id"),
                        "audit_rating": o.get("audit_rating"),
                    }
                    for o in (l.get("occurrences") or [])[:occurrence_cap]
                ],
                "occurrence_count": len(l.get("occurrences") or []),
                "reason": l.get("reason") or "",
            }
            for l in source_lines
        ]
        lines, lines_count = _capped(compact_lines, MAX_DASHBOARD_LINES)
        heat_list, heat_count = _capped(list(dash["heat_list"]), MAX_DASHBOARD_ROWS)
        deferrals, deferrals_count = _capped(list(dash["deferrals"]), MAX_DASHBOARD_ROWS)
        amendments, amendments_count = _capped(list(dash["amendments"]), MAX_DASHBOARD_ROWS)
        return {
            "year": dash["year"],
            "locked": dash["locked"],
            "headline": dash["headline"],
            "by_rating": dash["by_rating"],
            "by_origin": dash["by_origin"],
            "by_type": dash["by_type"],
            "coverage": dash["coverage"],
            "heat_list": heat_list,
            "heat_list_count": heat_count,
            "completed_vs_risk": dash["completed_vs_risk"],
            "deferrals": deferrals,
            "deferrals_count": deferrals_count,
            "amendments": amendments,
            "amendments_count": amendments_count,
            "plan_lines": lines,
            "plan_lines_count": lines_count,
        }

    if name == "list_plan_changes":
        yr = _resolve_year(workspace, params.get("year"))
        limit = max(1, min(_int_param(params, "limit", 40) or 40, MAX_LIST_CHANGES))
        entries = plan_store.list_changes(
            workspace,
            yr,
            source=params.get("source"),
            entity_id=params.get("entity_id"),
        )
        return {
            "year": yr,
            "total": len(entries),
            "returned": min(len(entries), limit),
            "changes": entries[:limit],
        }

    raise WorkspaceError(f"Unknown plan read tool '{name}'.")
