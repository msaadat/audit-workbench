"""Typed command-action definitions for Annual Audit Plan (``audit_plan``) workspaces.

Every action here is scoped strictly to ``audit_plan`` workspaces via
``workspace_kinds=(AUDIT_PLAN_WORKSPACE_KIND,)``, operates without target
resolution in the audit ``artifact_index`` (``target_kinds=()``), and executes
without blocking approval popups (``requires_approval=False``) — every mutation
is validated by the domain layer and recorded in the assessment's durable
change log with ``source="model"``, so the Changes tab says the assistant made
it.

Approving the plan is not here. Locking a year captures the approved baseline
and unlocking reopens it; both are a person's acts, made on the plan page, as
no action on the audit side signs anything off.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ..audit_plan import driver_evidence, methodology as meth_mod, store as plan_store
from ..workspaces import AUDIT_PLAN_WORKSPACE_KIND, Workspace, WorkspaceError

if TYPE_CHECKING:
    from .actions import ActionRegistry

STR = {"type": "string"}
INT = {"type": "integer"}
BOOL = {"type": "boolean"}
OBJ = {"type": "object"}
ARR = {"type": "array"}
ARR_STR = {"type": "array", "items": STR}

_PLAN_KINDS = (AUDIT_PLAN_WORKSPACE_KIND,)


def _require_plan_ws(workspace: Workspace) -> None:
    if getattr(workspace, "kind", "audit") != AUDIT_PLAN_WORKSPACE_KIND:
        raise WorkspaceError("This action is only available in audit_plan workspaces.")


def _resolve_year(workspace: Workspace, raw_year: Any) -> int:
    if raw_year is not None and str(raw_year).strip() != "":
        return plan_store._validate_year(raw_year)
    years = plan_store.list_years(workspace)
    if not years:
        raise WorkspaceError("No assessment year exists yet. Create one first with create_assessment_year.")
    return years[0]


def _resolve_unit_id(workspace: Workspace, year: int, raw_id: str) -> str:
    needle = str(raw_id or "").strip()
    if not needle:
        raise WorkspaceError("unit_id is required.")
    raw = plan_store._load_raw(workspace, year)
    units = raw.get("units") or []
    if any(str(u.get("id")) == needle for u in units):
        return needle
    by_name = [u for u in units if str(u.get("name") or "").casefold() == needle.casefold()]
    if len(by_name) == 1:
        return str(by_name[0]["id"])
    return needle


def _plan_receipt(
    action: dict,
    *,
    refs: list[str],
    result: dict,
) -> dict:
    return {
        "action_id": action["id"],
        "action_type": action["type"],
        "result": result,
        "result_refs": refs,
    }


def _reconcile_plan(_workspace: Workspace, _action: dict) -> str:
    return "committed"


# ------------------------------------------------------------------ methodology
# The top-level fields of a methodology, as ``methodology.validate_methodology``
# normalizes it and ``get_plan_methodology`` returns it.
METHODOLOGY_FIELDS = (
    "name", "groups", "factors", "score_formula", "rating_rule", "ratings",
    "matrix_row_group", "matrix_column_group", "matrix_bands", "rating_matrix",
    "override", "coverage", "opinions", "plan_line_types", "coverage_scenarios",
)


def _exec_save_plan_methodology(workspace: Workspace, action: dict, _run: dict) -> dict:
    """Change the named top-level fields; every field not named keeps its value.

    The store saves a whole definition, so the change is laid over the current
    one here: a model that sends only ``ratings`` must not reset the factors.
    """
    _require_plan_ws(workspace)
    args = dict(action.get("args") or {})
    changes = dict(args.get("methodology") or {}) if isinstance(args.get("methodology"), dict) else {}
    changes.update({key: args[key] for key in METHODOLOGY_FIELDS if key in args})
    unknown = sorted(set(changes) - set(METHODOLOGY_FIELDS) - {"version", "updated_at", "updated_by"})
    if unknown:
        raise WorkspaceError(
            f"Unknown methodology field(s): {', '.join(unknown)}. "
            f"The fields are: {', '.join(METHODOLOGY_FIELDS)}."
        )
    if not any(key in changes for key in METHODOLOGY_FIELDS):
        raise WorkspaceError("Name at least one methodology field to change.")
    current = meth_mod.load_methodology(workspace) or {}
    payload = {
        **{key: value for key, value in current.items() if key in METHODOLOGY_FIELDS},
        **{key: changes[key] for key in METHODOLOGY_FIELDS if key in changes},
    }
    before_version = current.get("version")
    saved = meth_mod.save_methodology(workspace, payload, actor="agent")
    return _plan_receipt(
        action,
        refs=["audit_plan:methodology"],
        result={
            "version": saved.get("version"),
            "new_version": saved.get("version") != before_version,
            "changed_fields": sorted(key for key in METHODOLOGY_FIELDS if key in changes),
            "name": saved.get("name"),
            "groups": [g.get("id") for g in saved.get("groups") or []],
            "factor_count": len(saved.get("factors") or []),
            "ratings": [r.get("id") for r in saved.get("ratings") or []],
            "scenarios": [sc.get("id") for sc in saved.get("coverage_scenarios") or []],
        },
    )


def _exec_switch_coverage_scenario(workspace: Workspace, action: dict, _run: dict) -> dict:
    _require_plan_ws(workspace)
    args = dict(action.get("args") or {})
    year = _resolve_year(workspace, args.get("year"))
    scenario_id = str(args.get("scenario_id") or "").strip()
    assess = plan_store.activate_scenario(workspace, year, scenario_id, actor="agent", source="model")
    return _plan_receipt(
        action,
        refs=[f"audit_plan:assessment.{year}"],
        result={
            "year": year,
            "active_scenario_id": assess.get("active_scenario_id"),
            "cycle_years": assess.get("cycle_years"),
            "summary": assess.get("summary"),
        },
    )


# ----------------------------------------------------------- years & lifecycle
def _exec_create_assessment_year(workspace: Workspace, action: dict, _run: dict) -> dict:
    _require_plan_ws(workspace)
    args = dict(action.get("args") or {})
    assess = plan_store.create_assessment(
        workspace,
        year=args.get("year"),
        as_of=str(args.get("as_of") or ""),
        carry_forward_from=args.get("carry_forward_from"),
        completion_outcomes=args.get("completion_outcomes"),
        methodology_version=args.get("methodology_version"),
        actor="agent",
    )
    yr = int(assess["year"])
    return _plan_receipt(
        action,
        refs=[f"audit_plan:assessment.{yr}"],
        result={
            "year": yr,
            "methodology_version": assess.get("methodology_version"),
            "carried_from_year": assess.get("carried_from_year"),
            "unit_count": len(assess.get("units") or []),
            "summary": assess.get("summary"),
        },
    )


def _exec_upgrade_assessment_methodology(workspace: Workspace, action: dict, _run: dict) -> dict:
    _require_plan_ws(workspace)
    args = dict(action.get("args") or {})
    year = _resolve_year(workspace, args.get("year"))
    assess = plan_store.apply_methodology_upgrade(
        workspace,
        year,
        target_version=args.get("target_version"),
        reason=str(args.get("reason") or ""),
        actor="agent",
        source="model",
    )
    return _plan_receipt(
        action,
        refs=[f"audit_plan:assessment.{year}"],
        result={
            "year": year,
            "methodology_version": assess.get("methodology_version"),
            "summary": assess.get("summary"),
        },
    )


# ----------------------------------------------------------- units & scores
def _exec_add_plan_unit(workspace: Workspace, action: dict, _run: dict) -> dict:
    _require_plan_ws(workspace)
    args = dict(action.get("args") or {})
    year = _resolve_year(workspace, args.get("year"))
    before_ids = {str(u["id"]) for u in (plan_store._load_raw(workspace, year).get("units") or [])}
    assess = plan_store.add_unit(workspace, year, args, actor="agent", source="model")
    created = next(
        (u for u in assess.get("units") or [] if str(u["id"]) not in before_ids),
        (assess.get("units") or [None])[-1],
    )
    created_id = str(created["id"]) if created else ""
    # Allow optional initial scores/rationale/override in the same call.
    score_keys = ("factors", "factor_notes", "rationale", "override", "override_justification")
    if created_id and any(k in args and args[k] is not None for k in score_keys):
        score_edit = {k: args[k] for k in score_keys if k in args and args[k] is not None}
        score_edit["unit_id"] = created_id
        if args.get("reason"):
            score_edit["reason"] = args["reason"]
        assess = plan_store.update_scores(
            workspace, year, [score_edit], actor="agent", source="model"
        )
        created = next((u for u in assess.get("units") or [] if str(u["id"]) == created_id), created)
    return _plan_receipt(
        action,
        refs=[f"audit_plan:assessment.{year}"],
        result={
            "year": year,
            "unit_id": created_id,
            "name": (created or {}).get("name"),
            "business_group": (created or {}).get("business_group"),
            "score": (created or {}).get("score"),
            "final_rating": (created or {}).get("final_rating"),
            "coverage": (created or {}).get("coverage"),
        },
    )


def _exec_update_plan_unit(workspace: Workspace, action: dict, _run: dict) -> dict:
    _require_plan_ws(workspace)
    args = dict(action.get("args") or {})
    year = _resolve_year(workspace, args.get("year"))
    uid = _resolve_unit_id(workspace, year, str(args.get("unit_id") or ""))
    assess = plan_store.update_unit(workspace, year, uid, args, actor="agent", source="model")
    unit = next((u for u in assess.get("units") or [] if str(u["id"]) == uid), {})
    return _plan_receipt(
        action,
        refs=[f"audit_plan:assessment.{year}"],
        result={
            "year": year,
            "unit_id": uid,
            "name": unit.get("name"),
            "business_group": unit.get("business_group"),
            "engagement": unit.get("engagement"),
            "in_scope": unit.get("in_scope"),
        },
    )


def _exec_delete_plan_unit(workspace: Workspace, action: dict, _run: dict) -> dict:
    _require_plan_ws(workspace)
    args = dict(action.get("args") or {})
    year = _resolve_year(workspace, args.get("year"))
    uid = _resolve_unit_id(workspace, year, str(args.get("unit_id") or ""))
    assess = plan_store.delete_unit(
        workspace, year, uid, reason=str(args.get("reason") or ""), actor="agent", source="model"
    )
    return _plan_receipt(
        action,
        refs=[f"audit_plan:assessment.{year}"],
        result={"year": year, "deleted_unit_id": uid, "remaining_units": len(assess.get("units") or [])},
    )


def _exec_update_unit_scores(workspace: Workspace, action: dict, _run: dict) -> dict:
    _require_plan_ws(workspace)
    args = dict(action.get("args") or {})
    year = _resolve_year(workspace, args.get("year"))
    raw_updates = args.get("updates")
    if raw_updates is None and args.get("unit_id"):
        raw_updates = [
            {
                k: v
                for k, v in args.items()
                if k in {"unit_id", "factors", "factor_notes", "rationale", "override", "override_justification", "reason"}
            }
        ]
    normalized_updates = []
    for item in raw_updates or []:
        if not isinstance(item, dict):
            raise WorkspaceError("Each score update must be an object.")
        edit = dict(item)
        edit["unit_id"] = _resolve_unit_id(workspace, year, str(edit.get("unit_id") or ""))
        normalized_updates.append(edit)
    assess = plan_store.update_scores(
        workspace, year, normalized_updates, actor="agent", source="model"
    )
    by_id = {str(u["id"]): u for u in assess.get("units") or []}
    updated_summary = [
        {
            "unit_id": edit["unit_id"],
            "name": (by_id.get(edit["unit_id"]) or {}).get("name"),
            "score": (by_id.get(edit["unit_id"]) or {}).get("score"),
            "computed_rating": (by_id.get(edit["unit_id"]) or {}).get("computed_rating"),
            "override": (by_id.get(edit["unit_id"]) or {}).get("override"),
            "final_rating": (by_id.get(edit["unit_id"]) or {}).get("final_rating"),
            "coverage": (by_id.get(edit["unit_id"]) or {}).get("coverage"),
        }
        for edit in normalized_updates
    ]
    return _plan_receipt(
        action,
        refs=[f"audit_plan:assessment.{year}"],
        result={
            "year": year,
            "updated_count": len(updated_summary),
            "units": updated_summary,
            "summary": assess.get("summary"),
        },
    )


def _exec_add_audit_history(workspace: Workspace, action: dict, _run: dict) -> dict:
    _require_plan_ws(workspace)
    args = dict(action.get("args") or {})
    year = _resolve_year(workspace, args.get("year"))
    uid = _resolve_unit_id(workspace, year, str(args.get("unit_id") or ""))
    payload = {
        "unit_id": uid,
        "year": args.get("audit_year"),
        "opinion": args.get("opinion"),
        "engagement": args.get("engagement"),
        "reason": args.get("reason"),
    }
    assess = plan_store.add_history_entry(workspace, year, payload, actor="agent", source="model")
    unit = next((u for u in assess.get("units") or [] if str(u["id"]) == uid), {})
    return _plan_receipt(
        action,
        refs=[f"audit_plan:assessment.{year}"],
        result={
            "year": year,
            "unit_id": uid,
            "last_audit_year": unit.get("last_audit_year"),
            "last_audit_opinion": unit.get("last_audit_opinion"),
            "due": unit.get("due"),
            "coverage": unit.get("coverage"),
        },
    )


def _exec_delete_audit_history(workspace: Workspace, action: dict, _run: dict) -> dict:
    _require_plan_ws(workspace)
    args = dict(action.get("args") or {})
    year = _resolve_year(workspace, args.get("year"))
    entry_id = str(args.get("entry_id") or "").strip()
    plan_store.delete_history_entry(workspace, year, entry_id, actor="agent", source="model")
    return _plan_receipt(
        action,
        refs=[f"audit_plan:assessment.{year}"],
        result={"year": year, "deleted_entry_id": entry_id},
    )


def _normalize_driver_indicators(raw_items: Any) -> list[dict]:
    if not isinstance(raw_items, list):
        return []
    out: list[dict] = []
    for item in raw_items:
        if isinstance(item, dict):
            metric = str(item.get("metric") or item.get("name") or "").strip()
            if not metric:
                continue
            out.append({
                "metric": metric,
                "prior": str(item.get("prior") or "").strip(),
                "current": str(item.get("current") or "").strip(),
                "note": str(item.get("note") or "").strip(),
                "source": str(item.get("source") or "").strip(),
            })
        elif str(item or "").strip():
            out.append({"metric": str(item).strip(), "prior": "", "current": "", "note": "", "source": ""})
    return out


def _normalize_driver_impacted(workspace: Workspace, year: int, raw_items: Any) -> list[dict]:
    if not isinstance(raw_items, list):
        return []
    out: list[dict] = []
    for item in raw_items:
        if isinstance(item, dict):
            uid = _resolve_unit_id(workspace, year, str(item.get("unit_id") or ""))
            out.append({
                **item,
                "unit_id": uid,
                "impact": str(item.get("impact") or ""),
                "direction": str(item.get("direction") or ""),
            })
        elif str(item or "").strip():
            uid = _resolve_unit_id(workspace, year, str(item))
            out.append({"unit_id": uid, "impact": "", "direction": ""})
    return out


# ----------------------------------------------------------- top-down drivers
def _archive_cited_pages(workspace: Workspace, payload: dict) -> list[str]:
    """Save the pages a driver cites as plan documents and cite those too."""
    archived = driver_evidence.archive(workspace, payload.get("external_sources") or [])
    if archived:
        sources = [str(s) for s in payload.get("sources") or []]
        payload["sources"] = [*sources, *[a for a in archived if a not in sources]]
    return archived


def _exec_add_top_down_driver(workspace: Workspace, action: dict, _run: dict) -> dict:
    _require_plan_ws(workspace)
    args = dict(action.get("args") or {})
    year = _resolve_year(workspace, args.get("year"))
    before_ids = {str(d.get("id")) for d in (plan_store._load_raw(workspace, year).get("drivers") or [])}
    payload = dict(args)
    if "indicators" in payload and isinstance(payload["indicators"], list):
        payload["indicators"] = _normalize_driver_indicators(payload["indicators"])
    if "impacted_units" in payload and isinstance(payload["impacted_units"], list):
        payload["impacted_units"] = _normalize_driver_impacted(workspace, year, payload["impacted_units"])
    driver_evidence.check(workspace, payload)
    archived = _archive_cited_pages(workspace, payload)
    assess = plan_store.add_driver(workspace.reload(), year, payload, actor="agent", source="model")
    created = next(
        (d for d in assess.get("drivers") or [] if str(d.get("id")) not in before_ids),
        (assess.get("drivers") or [None])[-1],
    )
    return _plan_receipt(
        action,
        refs=[f"audit_plan:assessment.{year}"],
        result={
            "year": year,
            "driver_id": (created or {}).get("id"),
            "area": (created or {}).get("area"),
            "indicators_count": len((created or {}).get("indicators") or []),
            "impacted_units": (created or {}).get("impacted_units") or [],
            "external_sources_count": len((created or {}).get("external_sources") or []),
            "archived_documents": archived,
        },
    )


def _exec_update_top_down_driver(workspace: Workspace, action: dict, _run: dict) -> dict:
    _require_plan_ws(workspace)
    args = dict(action.get("args") or {})
    year = _resolve_year(workspace, args.get("year"))
    driver_id = str(args.get("driver_id") or "").strip()
    payload = dict(args)
    if "indicators" in payload and isinstance(payload["indicators"], list):
        payload["indicators"] = _normalize_driver_indicators(payload["indicators"])
    if "impacted_units" in payload and isinstance(payload["impacted_units"], list):
        payload["impacted_units"] = _normalize_driver_impacted(workspace, year, payload["impacted_units"])
    current = next(
        (d for d in plan_store._load_raw(workspace, year).get("drivers") or [] if str(d.get("id")) == driver_id),
        None,
    )
    if current is not None:
        # The argument (text, indicators, citations) must stand on evidence;
        # moving which units a driver touches does not re-argue it.
        argues = bool({"risk_factors", "assessment", "indicators", "sources", "external_sources"} & set(payload))
        driver_evidence.check(
            workspace,
            {
                "sources": payload.get("sources", current.get("sources") or []),
                "external_sources": payload.get("external_sources", current.get("external_sources") or []),
                "indicators": payload.get("indicators") or [],
            },
            require_citation=argues,
            prior_urls=[str(e.get("url") or "") for e in current.get("external_sources") or [] if isinstance(e, dict)],
        )
    archived: list[str] = []
    if "external_sources" in payload:
        # Archived pages join the driver's citations; they do not replace them.
        if "sources" not in payload and current is not None:
            payload["sources"] = list(current.get("sources") or [])
        archived = _archive_cited_pages(workspace, payload)
    assess = plan_store.update_driver(workspace.reload(), year, driver_id, payload, actor="agent", source="model")
    driver = next((d for d in assess.get("drivers") or [] if str(d.get("id")) == driver_id), {})
    return _plan_receipt(
        action,
        refs=[f"audit_plan:assessment.{year}"],
        result={
            "year": year,
            "driver_id": driver_id,
            "area": driver.get("area"),
            "indicators_count": len(driver.get("indicators") or []),
            "impacted_units": driver.get("impacted_units") or [],
            "external_sources_count": len(driver.get("external_sources") or []),
            "archived_documents": archived,
        },
    )


def _exec_save_research_note(workspace: Workspace, action: dict, _run: dict) -> dict:
    from .. import document_search, documents
    from ..workspaces import slugify

    _require_plan_ws(workspace)
    args = dict(action.get("args") or {})
    title = str(args.get("title") or "").strip()
    content = str(args.get("content") or args.get("markdown") or "").strip()
    if not title:
        raise WorkspaceError("Research note title is required.")
    if not content:
        raise WorkspaceError("Research note content is required.")
    raw_name = str(args.get("filename") or "").strip()
    if raw_name:
        filename = raw_name if raw_name.lower().endswith(".md") else f"{raw_name}.md"
    else:
        filename = f"{slugify(title)[:64] or 'research-note'}.md"
    body = content if content.lstrip().startswith("#") else f"# {title}\n\n{content}\n"
    doc = documents.add_document(
        workspace,
        filename,
        body.encode("utf-8"),
        category="",
        note=driver_evidence.RESEARCH_NOTE_MARK,
        replace=True,
    )
    # The file is named from a slug; the document list shows the note's own title.
    doc = documents.update_document(workspace, doc["id"], {"title": title})
    try:
        document_search.enqueue_indexing(workspace, [doc["id"]], reason="research_note")
    except Exception:
        pass
    return _plan_receipt(
        action,
        refs=[f"document:{doc['id']}"],
        result={
            "document_id": doc["id"],
            "title": doc.get("title") or title,
            "source": doc.get("source") or filename,
            "note": (
                f"Saved as workspace document '{doc['id']}'. You can cite it in "
                "add_top_down_driver(sources=[...]) or pass document:"
                f"{doc['id']} to risk.revised."
            ),
        },
    )


def _exec_delete_top_down_driver(workspace: Workspace, action: dict, _run: dict) -> dict:
    _require_plan_ws(workspace)
    args = dict(action.get("args") or {})
    year = _resolve_year(workspace, args.get("year"))
    driver_id = str(args.get("driver_id") or "").strip()
    assess = plan_store.delete_driver(
        workspace, year, driver_id, reason=str(args.get("reason") or ""), actor="agent", source="model"
    )
    return _plan_receipt(
        action,
        refs=[f"audit_plan:assessment.{year}"],
        result={"year": year, "deleted_driver_id": driver_id, "remaining_drivers": len(assess.get("drivers") or [])},
    )


# ------------------------------------------------------- plan lines & deferrals
def _exec_add_plan_line(workspace: Workspace, action: dict, _run: dict) -> dict:
    _require_plan_ws(workspace)
    args = dict(action.get("args") or {})
    year = _resolve_year(workspace, args.get("year"))
    before_ids = {str(l.get("id")) for l in (plan_store._load_raw(workspace, year).get("plan_lines") or [])}
    payload = dict(args)
    if isinstance(payload.get("unit_ids"), list):
        payload["unit_ids"] = [_resolve_unit_id(workspace, year, str(u)) for u in payload["unit_ids"]]
    assess = plan_store.add_plan_line(workspace, year, payload, actor="agent", source="model")
    created = next(
        (l for l in assess.get("plan_lines") or [] if str(l.get("id")) not in before_ids),
        None,
    )
    return _plan_receipt(
        action,
        refs=[f"audit_plan:assessment.{year}"],
        result={
            "year": year,
            "line_id": (created or {}).get("id"),
            "title": (created or {}).get("title"),
            "origin": (created or {}).get("origin"),
            "type": (created or {}).get("type"),
            "unit_ids": (created or {}).get("unit_ids") or [],
        },
    )


def _exec_update_plan_line(workspace: Workspace, action: dict, _run: dict) -> dict:
    _require_plan_ws(workspace)
    args = dict(action.get("args") or {})
    year = _resolve_year(workspace, args.get("year"))
    line_id = str(args.get("line_id") or "").strip()
    payload = dict(args)
    if isinstance(payload.get("unit_ids"), list):
        payload["unit_ids"] = [_resolve_unit_id(workspace, year, str(u)) for u in payload["unit_ids"]]
    assess = plan_store.update_plan_line(workspace, year, line_id, payload, actor="agent", source="model")
    line = next((l for l in assess.get("plan_lines") or [] if str(l.get("id")) == line_id), {})
    return _plan_receipt(
        action,
        refs=[f"audit_plan:assessment.{year}"],
        result={
            "year": year,
            "line_id": line_id,
            "title": line.get("title"),
            "type": line.get("type"),
            "unit_ids": line.get("unit_ids") or [],
        },
    )


def _exec_defer_plan_line(workspace: Workspace, action: dict, _run: dict) -> dict:
    _require_plan_ws(workspace)
    args = dict(action.get("args") or {})
    year = _resolve_year(workspace, args.get("year"))
    payload = dict(args)
    if payload.get("unit_id"):
        payload["unit_id"] = _resolve_unit_id(workspace, year, str(payload["unit_id"]))
    before_ids = {str(d.get("id")) for d in (plan_store._load_raw(workspace, year).get("deferrals") or [])}
    assess = plan_store.add_deferral(workspace, year, payload, actor="agent", source="model")
    created = next(
        (d for d in assess.get("deferrals") or [] if str(d.get("id")) not in before_ids),
        None,
    )
    return _plan_receipt(
        action,
        refs=[f"audit_plan:assessment.{year}"],
        result={
            "year": year,
            "deferral_id": (created or {}).get("id"),
            "unit_id": (created or {}).get("unit_id"),
            "engagement": (created or {}).get("engagement"),
            "summary": assess.get("summary"),
        },
    )


def _exec_remove_deferral(workspace: Workspace, action: dict, _run: dict) -> dict:
    _require_plan_ws(workspace)
    args = dict(action.get("args") or {})
    year = _resolve_year(workspace, args.get("year"))
    deferral_id = str(args.get("deferral_id") or "").strip()
    assess = plan_store.remove_deferral(
        workspace, year, deferral_id, reason=str(args.get("reason") or ""), actor="agent", source="model"
    )
    return _plan_receipt(
        action,
        refs=[f"audit_plan:assessment.{year}"],
        result={"year": year, "removed_deferral_id": deferral_id, "summary": assess.get("summary")},
    )


def _exec_cancel_plan_line(workspace: Workspace, action: dict, _run: dict) -> dict:
    _require_plan_ws(workspace)
    args = dict(action.get("args") or {})
    year = _resolve_year(workspace, args.get("year"))
    line_id = str(args.get("line_id") or "").strip()
    assess = plan_store.cancel_plan_line(
        workspace, year, line_id, reason=str(args.get("reason") or ""), actor="agent", source="model"
    )
    return _plan_receipt(
        action,
        refs=[f"audit_plan:assessment.{year}"],
        result={"year": year, "cancelled_line_id": line_id, "summary": assess.get("summary")},
    )


def _exec_cancel_plan_occurrence(workspace: Workspace, action: dict, _run: dict) -> dict:
    _require_plan_ws(workspace)
    args = dict(action.get("args") or {})
    year = _resolve_year(workspace, args.get("year"))
    line_id = str(args.get("line_id") or "").strip()
    occurrence_id = str(args.get("occurrence_id") or "").strip()
    plan_store.cancel_occurrence(
        workspace,
        year,
        line_id,
        occurrence_id,
        reason=str(args.get("reason") or ""),
        actor="agent",
        source="model",
    )
    return _plan_receipt(
        action,
        refs=[f"audit_plan:assessment.{year}"],
        result={"year": year, "line_id": line_id, "cancelled_occurrence_id": occurrence_id},
    )


# --------------------------------------------------------------- engagements
def _exec_start_plan_engagement(workspace: Workspace, action: dict, _run: dict) -> dict:
    from ..audit_plan import engagements

    _require_plan_ws(workspace)
    args = dict(action.get("args") or {})
    year = _resolve_year(workspace, args.get("year"))
    line_id = str(args.get("line_id") or "").strip()
    res = engagements.start_engagement(
        workspace,
        year,
        line_id,
        name=args.get("name"),
        description=args.get("description"),
        occurrence_id=args.get("occurrence_id"),
        actor="agent",
        source="model",
    )
    eng = res.get("workspace") or {}
    extract = res.get("extract") or {}
    return _plan_receipt(
        action,
        refs=[f"audit_plan:assessment.{year}"],
        result={
            "year": year,
            "line_id": line_id,
            "engagement_workspace_id": eng.get("id"),
            "engagement_name": eng.get("name"),
            "extract_basis_sha1": extract.get("basis_sha1"),
        },
    )


def _exec_link_plan_engagement(workspace: Workspace, action: dict, _run: dict) -> dict:
    from ..audit_plan import engagements

    _require_plan_ws(workspace)
    args = dict(action.get("args") or {})
    year = _resolve_year(workspace, args.get("year"))
    line_id = str(args.get("line_id") or "").strip()
    target_ws_id = str(args.get("workspace_id") or "").strip()
    res = engagements.link_engagement(
        workspace,
        year,
        line_id,
        workspace_id=target_ws_id,
        occurrence_id=args.get("occurrence_id"),
        actor="agent",
        source="model",
    )
    extract = res.get("extract") or {}
    return _plan_receipt(
        action,
        refs=[f"audit_plan:assessment.{year}"],
        result={
            "year": year,
            "line_id": line_id,
            "linked_workspace_id": target_ws_id,
            "extract_basis_sha1": extract.get("basis_sha1"),
        },
    )


def _exec_unlink_plan_engagement(workspace: Workspace, action: dict, _run: dict) -> dict:
    from ..audit_plan import engagements

    _require_plan_ws(workspace)
    args = dict(action.get("args") or {})
    year = _resolve_year(workspace, args.get("year"))
    line_id = str(args.get("line_id") or "").strip()
    engagements.unlink_engagement(
        workspace,
        year,
        line_id,
        occurrence_id=args.get("occurrence_id"),
        reason=str(args.get("reason") or ""),
        actor="agent",
        source="model",
    )
    return _plan_receipt(
        action,
        refs=[f"audit_plan:assessment.{year}"],
        result={"year": year, "line_id": line_id, "unlinked": True},
    )


def _exec_complete_plan_line_outside(workspace: Workspace, action: dict, _run: dict) -> dict:
    from ..audit_plan import engagements

    _require_plan_ws(workspace)
    args = dict(action.get("args") or {})
    year = _resolve_year(workspace, args.get("year"))
    line_id = str(args.get("line_id") or "").strip()
    res = engagements.complete_outside_app(
        workspace,
        year,
        line_id,
        opinion=str(args.get("opinion") or ""),
        reason=str(args.get("reason") or ""),
        occurrence_id=args.get("occurrence_id"),
        actor="agent",
        source="model",
    )
    return _plan_receipt(
        action,
        refs=[f"audit_plan:assessment.{year}"],
        result={
            "year": year,
            "line_id": line_id,
            "opinion": args.get("opinion"),
            "completed_outside_app": True,
            "history_synced": bool(res.get("history_synced", True)),
        },
    )


# --------------------------------------------------------------- registration
def register_all(registry: ActionRegistry) -> None:
    from .actions import ActionDefinition

    def _add(
        type_: str,
        description: str,
        risk: str,
        executor,
        *,
        required: tuple[str, ...] = (),
        properties: dict | None = None,
    ) -> None:
        schema = {
            "type": "object",
            "properties": properties or {},
            **({"required": list(required)} if required else {}),
        }
        registry.register(
            ActionDefinition(
                type=type_,
                version=1,
                description=description,
                input_schema=schema,
                output_schema={"type": "object"},
                target_kinds=(),
                risk=risk,
                model_usage="none",
                failure_policy="stop_dependents",
                executor=executor,
                reconciler=_reconcile_plan,
                workspace_kinds=_PLAN_KINDS,
                requires_approval=False,
            )
        )

    _add(
        "save_plan_methodology",
        "Change the risk assessment methodology (saves a new version). Read it first "
        "with get_plan_methodology: each field you pass replaces that field whole, in "
        "the shape get_plan_methodology returns, and every field you leave out keeps "
        "its current value. Open years stay on their version until "
        "upgrade_assessment_methodology moves them.",
        "reversible_mutation",
        _exec_save_plan_methodology,
        properties={
            "name": STR,
            "groups": ARR,
            "factors": ARR,
            "score_formula": STR,
            "rating_rule": STR,
            "ratings": ARR,
            "matrix_row_group": STR,
            "matrix_column_group": STR,
            "matrix_bands": OBJ,
            "rating_matrix": OBJ,
            "override": OBJ,
            "coverage": OBJ,
            "opinions": ARR,
            "plan_line_types": ARR_STR,
            "coverage_scenarios": ARR,
        },
    )
    _add(
        "switch_coverage_scenario",
        "Activate one of the methodology's coverage scenarios on an assessment year (recomputes due units and plan lines).",
        "reversible_mutation",
        _exec_switch_coverage_scenario,
        required=("scenario_id",),
        properties={"year": INT, "scenario_id": STR},
    )
    _add(
        "create_assessment_year",
        "Create a new assessment year, optionally carrying forward units, scores, drivers, and audit history from a prior year.",
        "create",
        _exec_create_assessment_year,
        required=("year",),
        properties={
            "year": INT,
            "as_of": STR,
            "carry_forward_from": INT,
            "completion_outcomes": ARR,
            "methodology_version": INT,
        },
    )
    _add(
        "upgrade_assessment_methodology",
        "Upgrade an open assessment year to a newer saved methodology version.",
        "reversible_mutation",
        _exec_upgrade_assessment_methodology,
        properties={"year": INT, "target_version": INT, "reason": STR},
    )
    _add(
        "add_plan_unit",
        "Add a new auditable unit to an assessment year (optionally with initial factor scores, rationale, or override).",
        "create",
        _exec_add_plan_unit,
        required=("name",),
        properties={
            "year": INT,
            "name": STR,
            "business_group": STR,
            "engagement": STR,
            "description": STR,
            "materiality_basis": STR,
            "in_scope": BOOL,
            "factors": OBJ,
            "factor_notes": OBJ,
            "rationale": STR,
            "override": STR,
            "override_justification": STR,
            "reason": STR,
        },
    )
    _add(
        "update_plan_unit",
        "Update metadata on an existing auditable unit (name, business_group, engagement grouping, description, materiality_basis, or in_scope).",
        "reversible_mutation",
        _exec_update_plan_unit,
        required=("unit_id",),
        properties={
            "year": INT,
            "unit_id": STR,
            "name": STR,
            "business_group": STR,
            "engagement": STR,
            "description": STR,
            "materiality_basis": STR,
            "in_scope": BOOL,
            "reason": STR,
        },
    )
    _add(
        "delete_plan_unit",
        "Remove an auditable unit from an assessment year.",
        "destructive",
        _exec_delete_plan_unit,
        required=("unit_id",),
        properties={"year": INT, "unit_id": STR, "reason": STR},
    )
    _add(
        "update_unit_scores",
        "Update factor scores, factor notes, rationale, or rating override on one or more units. Pass 'updates' (list of {unit_id, factors?, factor_notes?, rationale?, override?, override_justification?, reason?}) or single-unit fields directly.",
        "reversible_mutation",
        _exec_update_unit_scores,
        properties={
            "year": INT,
            "updates": ARR,
            "unit_id": STR,
            "factors": OBJ,
            "factor_notes": OBJ,
            "rationale": STR,
            "override": STR,
            "override_justification": STR,
            "reason": STR,
        },
    )
    _add(
        "add_audit_history",
        "Record or update a prior audit history entry for a unit (used to compute when the unit is next due).",
        "create",
        _exec_add_audit_history,
        required=("unit_id", "audit_year"),
        properties={
            "year": INT,
            "unit_id": STR,
            "audit_year": INT,
            "opinion": STR,
            "engagement": STR,
            "reason": STR,
        },
    )
    _add(
        "delete_audit_history",
        "Delete an audit history entry by entry_id.",
        "destructive",
        _exec_delete_audit_history,
        required=("entry_id",),
        properties={"year": INT, "entry_id": STR},
    )
    _add(
        "add_top_down_driver",
        "Add a top-down risk driver (area, risk_factors, assessment, indicators as [{metric, prior, current, note, source}], impacted_units as [{unit_id, impact, direction}] where direction is increased, decreased or unchanged (the unit's inherent risk), workspace document sources, and external_sources as [{title, url, publisher?, published_date?, retrieved_at?}]). Refused unless it cites a fetched page or an uploaded document; each indicator's figures must appear in its source as stated.",
        "create",
        _exec_add_top_down_driver,
        required=("area",),
        properties={
            "year": INT,
            "area": STR,
            "risk_factors": STR,
            "assessment": STR,
            "indicators": ARR,
            "impacted_units": ARR,
            "sources": ARR_STR,
            "external_sources": ARR,
            "reason": STR,
        },
    )
    _add(
        "update_top_down_driver",
        "Update an existing top-down risk driver (area, risk_factors, assessment, indicators, impacted_units, workspace document sources, or external_sources).",
        "reversible_mutation",
        _exec_update_top_down_driver,
        required=("driver_id",),
        properties={
            "year": INT,
            "driver_id": STR,
            "area": STR,
            "risk_factors": STR,
            "assessment": STR,
            "indicators": ARR,
            "impacted_units": ARR,
            "sources": ARR_STR,
            "external_sources": ARR,
            "reason": STR,
        },
    )
    _add(
        "save_research_note",
        "Save a dated Markdown external-research brief (macroeconomic, regulatory, or industry findings with source URLs and metrics) into workspace Documents so it is preserved as durable evidence and can be cited by top-down drivers or risk.revised.",
        "create",
        _exec_save_research_note,
        required=("title", "content"),
        properties={
            "title": STR,
            "content": STR,
            "filename": STR,
        },
    )
    _add(
        "delete_top_down_driver",
        "Delete a top-down risk driver.",
        "destructive",
        _exec_delete_top_down_driver,
        required=("driver_id",),
        properties={"year": INT, "driver_id": STR, "reason": STR},
    )
    _add(
        "add_plan_line",
        "Add a manual annual plan line (origin='scoped_in' for scoping in non-due units with a reason, or origin='other' for regulatory/mandatory/ad-hoc/clubbed engagements).",
        "create",
        _exec_add_plan_line,
        properties={
            "year": INT,
            "title": STR,
            "origin": {"type": "string", "enum": ["scoped_in", "other"]},
            "type": STR,
            "unit_ids": ARR_STR,
            "frequency": {"type": "string", "enum": ["one_off", "monthly", "quarterly", "semi_annual", "custom"]},
            "occurrence_count": INT,
            "due_days_after_period": INT,
            "entities": INT,
            "recurring": BOOL,
            "notes": STR,
            "reason": STR,
        },
    )
    _add(
        "update_plan_line",
        "Update a manual annual plan line (title, type, clubbed unit_ids, frequency, recurring flag, or notes).",
        "reversible_mutation",
        _exec_update_plan_line,
        required=("line_id",),
        properties={
            "year": INT,
            "line_id": STR,
            "title": STR,
            "type": STR,
            "unit_ids": ARR_STR,
            "frequency": {"type": "string", "enum": ["one_off", "monthly", "quarterly", "semi_annual", "custom"]},
            "occurrence_count": INT,
            "due_days_after_period": INT,
            "entities": INT,
            "recurring": BOOL,
            "notes": STR,
            "reason": STR,
        },
    )
    _add(
        "defer_plan_line",
        "Defer a due unit or due engagement out of the assessment year with a mandatory reason.",
        "reversible_mutation",
        _exec_defer_plan_line,
        required=("reason",),
        properties={"year": INT, "unit_id": STR, "engagement": STR, "reason": STR},
    )
    _add(
        "remove_deferral",
        "Remove a deferral so the unit or engagement returns to the annual plan.",
        "reversible_mutation",
        _exec_remove_deferral,
        required=("deferral_id",),
        properties={"year": INT, "deferral_id": STR, "reason": STR},
    )
    _add(
        "cancel_plan_line",
        "Cancel an annual plan line with a mandatory reason. Cannot be undone.",
        "destructive",
        _exec_cancel_plan_line,
        required=("line_id", "reason"),
        properties={"year": INT, "line_id": STR, "reason": STR},
    )
    _add(
        "cancel_plan_occurrence",
        "Cancel a single occurrence of a recurring/frequency-based plan line with a mandatory reason. Cannot be undone.",
        "destructive",
        _exec_cancel_plan_occurrence,
        required=("line_id", "occurrence_id", "reason"),
        properties={"year": INT, "line_id": STR, "occurrence_id": STR, "reason": STR},
    )
    _add(
        "start_plan_engagement",
        "Start a new audit engagement workspace from a plan line (and file the read-only risk assessment extract in it).",
        "create",
        _exec_start_plan_engagement,
        required=("line_id",),
        properties={
            "year": INT,
            "line_id": STR,
            "name": STR,
            "description": STR,
            "occurrence_id": STR,
        },
    )
    _add(
        "link_plan_engagement",
        "Link an existing audit engagement workspace to a plan line (and file the read-only risk extract).",
        "reversible_mutation",
        _exec_link_plan_engagement,
        required=("line_id", "workspace_id"),
        properties={"year": INT, "line_id": STR, "workspace_id": STR, "occurrence_id": STR},
    )
    _add(
        "unlink_plan_engagement",
        "Unlink an audit engagement workspace from a plan line.",
        "reversible_mutation",
        _exec_unlink_plan_engagement,
        required=("line_id",),
        properties={"year": INT, "line_id": STR, "occurrence_id": STR, "reason": STR},
    )
    _add(
        "complete_plan_line_outside",
        "Mark a plan line (or occurrence) completed outside the app with an audit opinion, syncing unit audit history.",
        "create",
        _exec_complete_plan_line_outside,
        required=("line_id", "opinion"),
        properties={
            "year": INT,
            "line_id": STR,
            "opinion": STR,
            "reason": STR,
            "occurrence_id": STR,
        },
    )
