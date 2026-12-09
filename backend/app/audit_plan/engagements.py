"""Phase 5: Engagements started from the plan, risk assessment extract, derived
execution statuses, completion -> audit history sync, and the Plan Dashboard
(§4.7, §7).
"""

from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from .. import auth, engagement_progress, projection_cache, registry, report as report_mod
from ..workspaces import (
    AUDIT_PLAN_WORKSPACE_KIND,
    DEFAULT_WORKSPACE_KIND,
    Workspace,
    WorkspaceConflict,
    WorkspaceError,
    create_workspace,
    delete_workspace,
    open_workspace,
    workspace_write_lock,
    write_json_atomic,
)
from . import engine, methodology as meth_mod, store as plan_store

RISK_EXTRACT_RELPATH = "Planning/risk_extract.json"

EXECUTION_STATUSES = (
    "not_started",
    "planning",
    "fieldwork",
    "reporting",
    "completed",
    "completed_outside",
    "deferred",
    "cancelled",
    "inaccessible",
)

COMPLETED_STATUSES = frozenset({"completed", "completed_outside"})


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _extract_path(audit_ws: Workspace) -> Path:
    return audit_ws.root / RISK_EXTRACT_RELPATH


def _canonical_sha1(value: object) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha1(raw).hexdigest()


# ------------------------------------------------------------ risk extract I/O
def read_risk_extract(audit_ws: Workspace) -> dict | None:
    """Return the read-only risk assessment extract stored in an audit workspace, or None."""
    path = _extract_path(audit_ws)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def _find_line_and_occurrence(
    computed: dict,
    line_id: str,
    occurrence_id: str | None = None,
) -> tuple[dict, dict | None]:
    line = next((item for item in computed.get("plan_lines") or [] if str(item["id"]) == str(line_id)), None)
    if line is None:
        raise WorkspaceError(f"Plan line '{line_id}' not found in assessment {computed['year']}.")
    if occurrence_id is None:
        return line, None
    occ = next(
        (item for item in line.get("occurrences") or [] if str(item["id"]) == str(occurrence_id)),
        None,
    )
    if occ is None:
        raise WorkspaceError(f"Occurrence '{occurrence_id}' not found on plan line '{line_id}'.")
    return line, occ


def build_risk_extract(
    plan_ws: Workspace,
    year: int,
    line_id: str,
    *,
    occurrence_id: str | None = None,
) -> dict:
    """Build the read-only risk assessment extract snapshot for a plan line/occurrence (§4.7)."""
    computed = plan_store.get_assessment(plan_ws, int(year))
    line, occ = _find_line_and_occurrence(computed, line_id, occurrence_id)

    unit_ids = set(str(u) for u in (line.get("unit_ids") or []))
    units_snapshot: list[dict] = []
    for u in computed.get("units") or []:
        if str(u["id"]) in unit_ids:
            units_snapshot.append({
                "id": u["id"],
                "name": u["name"],
                "business_group": u.get("business_group") or "",
                "engagement": u.get("engagement") or "",
                "description": u.get("description") or "",
                "materiality_basis": u.get("materiality_basis") or "",
                "factors": dict(u.get("factors") or {}),
                "factor_notes": dict(u.get("factor_notes") or {}),
                "group_totals": dict(u.get("group_totals") or {}),
                "score": u.get("score"),
                "computed_rating": u.get("computed_rating"),
                "override": u.get("override"),
                "override_justification": u.get("override_justification") or "",
                "final_rating": u.get("final_rating"),
                "rationale": u.get("rationale") or "",
                "last_audit_year": u.get("last_audit_year"),
                "last_audit_opinion": u.get("last_audit_opinion"),
                "years_since": u.get("years_since"),
                "cycle_years": u.get("cycle_years"),
            })

    drivers_snapshot: list[dict] = []
    for drv in computed.get("drivers") or []:
        impacted = [
            imp
            for imp in (drv.get("impacted_units") or [])
            if str(imp.get("unit_id") or "") in unit_ids
        ]
        if impacted:
            drivers_snapshot.append({
                "id": drv.get("id"),
                "area": drv.get("area") or "",
                "risk_factors": drv.get("risk_factors") or "",
                "assessment": drv.get("assessment") or "",
                "indicators": list(drv.get("indicators") or []),
                "impacted_units": impacted,
                "sources": list(drv.get("sources") or []),
            })

    material = {
        "year": int(year),
        "methodology_version": computed.get("methodology_version"),
        "line_title": line.get("title"),
        "line_type": line.get("type"),
        "line_reason": line.get("reason"),
        "units": units_snapshot,
        "drivers": drivers_snapshot,
    }

    return {
        "schema_version": 1,
        "source": {
            "plan_workspace_id": plan_ws.id,
            "plan_workspace_name": plan_ws.name,
            "year": int(year),
            "line_id": str(line["id"]),
            "occurrence_id": str(occ["id"]) if occ else None,
            "engagement_title": str(occ["label"]) if occ else str(line.get("title") or ""),
            "line_type": str(line.get("type") or ""),
            "line_origin": str(line.get("origin") or ""),
            "line_reason": str(line.get("reason") or ""),
        },
        "snapshot_at": _utcnow(),
        "basis_sha1": _canonical_sha1(material),
        "methodology_version": computed.get("methodology_version"),
        "units": units_snapshot,
        "drivers": drivers_snapshot,
    }


def write_risk_extract(audit_ws: Workspace, extract: dict) -> dict:
    """Persist ``Planning/risk_extract.json`` inside an audit workspace."""
    with workspace_write_lock(audit_ws.root):
        path = _extract_path(audit_ws)
        path.parent.mkdir(parents=True, exist_ok=True)
        write_json_atomic(path, extract)
        audit_ws.save()
    return extract


def get_risk_extract_status(audit_ws: Workspace, *, actor=None) -> dict:
    """Return the audit workspace's risk extract along with live staleness status (§4.7).

    Never mutates the extract automatically; when the source plan changed for the
    covered units, reports ``stale=True`` so the auditor can explicitly refresh.
    """
    extract = read_risk_extract(audit_ws)
    if extract is None:
        return {"has_extract": False, "extract": None, "stale": False, "source_available": False}

    src = extract.get("source") or {}
    plan_ws_id = str(src.get("plan_workspace_id") or "").strip()
    year = src.get("year")
    line_id = str(src.get("line_id") or "").strip()
    occ_id = src.get("occurrence_id")

    stale = False
    source_available = False
    source_error: str | None = None
    if plan_ws_id and year is not None and line_id:
        try:
            principal = actor if actor is not None else auth.current_principal()
            plan_ws = open_workspace(principal, plan_ws_id, expected_kind=AUDIT_PLAN_WORKSPACE_KIND)
            latest = build_risk_extract(plan_ws, int(year), line_id, occurrence_id=occ_id)
            source_available = True
            stale = latest["basis_sha1"] != extract.get("basis_sha1")
        except WorkspaceError as err:
            source_error = str(err)

    return {
        "has_extract": True,
        "extract": extract,
        "stale": stale,
        "source_available": source_available,
        "source_error": source_error,
    }


def refresh_risk_extract(audit_ws: Workspace, *, actor=None) -> dict:
    """Explicitly refresh an audit workspace's risk extract from its source plan (§4.7)."""
    current = read_risk_extract(audit_ws)
    if current is None:
        raise WorkspaceError("This engagement is not linked to an annual audit plan.")
    src = current.get("source") or {}
    plan_ws_id = str(src.get("plan_workspace_id") or "").strip()
    year = src.get("year")
    line_id = str(src.get("line_id") or "").strip()
    occ_id = src.get("occurrence_id")
    if not plan_ws_id or year is None or not line_id:
        raise WorkspaceError("Risk assessment extract is missing its source plan link.")
    principal = actor if actor is not None else auth.current_principal()
    plan_ws = open_workspace(principal, plan_ws_id, expected_kind=AUDIT_PLAN_WORKSPACE_KIND)
    fresh = build_risk_extract(plan_ws, int(year), line_id, occurrence_id=occ_id)
    write_risk_extract(audit_ws, fresh)
    return {
        "has_extract": True,
        "extract": fresh,
        "stale": False,
        "source_available": True,
        "source_error": None,
    }


# ----------------------------------------------------------- start / link / unlink
def _target_key(line_id: str, occurrence_id: str | None = None) -> str:
    return str(occurrence_id) if occurrence_id else str(line_id)


def _sync_manual_occurrence_link(raw: dict, line_id: str, occurrence_id: str | None, ws_id: str | None) -> None:
    if not occurrence_id:
        return
    for line in raw.get("plan_lines") or []:
        if str(line.get("id")) != str(line_id):
            continue
        for occ in line.get("occurrences") or []:
            if str(occ.get("id")) == str(occurrence_id):
                occ["linked_workspace_id"] = ws_id
                return


def start_engagement(
    plan_ws: Workspace,
    year: int,
    line_id: str,
    *,
    name: str | None = None,
    description: str | None = None,
    occurrence_id: str | None = None,
    actor: str = "person",
    source: str = "person",
    principal=None,
) -> dict:
    """Create a new audit workspace for a plan line (or occurrence) and link both ways (§4.7)."""
    computed = plan_store.get_assessment(plan_ws, int(year))
    line, occ = _find_line_and_occurrence(computed, line_id, occurrence_id)

    if occ is None and line.get("frequency", "one_off") != "one_off":
        raise WorkspaceError(
            "Frequency-based plan lines are started per occurrence; specify occurrence_id."
        )
    if (occ or line).get("status") == "cancelled":
        raise WorkspaceError("Cannot start an engagement for a cancelled plan item.")

    key = _target_key(line_id, occurrence_id)
    raw_check = plan_store._load_raw(plan_ws, int(year))
    existing_link = (raw_check.get("line_links") or {}).get(key) or {}
    if existing_link.get("workspace_id"):
        raise WorkspaceError(
            f"This plan item is already linked to engagement '{existing_link.get('workspace_name') or existing_link['workspace_id']}'."
        )

    default_name = str(occ["label"]) if occ else f"{line['title']} {int(year)}"
    ws_name = str(name or "").strip() or default_name
    ws_desc = str(description or "").strip() or (
        f"Started from {plan_ws.name} ({int(year)}) — {line.get('type') or line.get('origin') or 'Plan'}"
    )

    owner_principal = principal if principal is not None else auth.current_principal()
    extract = build_risk_extract(plan_ws, int(year), line_id, occurrence_id=occurrence_id)
    audit_ws = create_workspace(
        ws_name,
        ws_desc,
        actor=owner_principal,
        kind=DEFAULT_WORKSPACE_KIND,
    )
    try:
        write_risk_extract(audit_ws, extract)
        _commit_start_link(plan_ws, int(year), line_id, occurrence_id, key, audit_ws, actor, source)
    except BaseException:
        # The link was refused (another request linked this item first, or the
        # plan moved under us): the workspace made for it must not outlive it.
        try:
            delete_workspace(audit_ws.id, actor=owner_principal)
        except Exception:
            pass
        raise

    return {
        "workspace": audit_ws.summary(),
        "extract": extract,
        "dashboard": get_dashboard(plan_ws, int(year), actor=owner_principal),
    }


def _commit_start_link(
    plan_ws: Workspace,
    year: int,
    line_id: str,
    occurrence_id: str | None,
    key: str,
    audit_ws: Workspace,
    actor: str,
    source: str = "person",
) -> None:
    with meth_mod.plan_write(plan_ws):
        raw = plan_store._load_raw(plan_ws, int(year))
        links = raw.setdefault("line_links", {})
        _refuse_existing_link(links.get(key), audit_ws.id)
        links[key] = {
            "workspace_id": audit_ws.id,
            "workspace_name": audit_ws.name,
            "linked_at": _utcnow(),
            "linked_by": actor,
            "status_override": None,
            "outside_opinion": None,
            "outside_reason": None,
            "outside_completed_at": None,
            "outside_completed_by": None,
            "history_synced_opinion": None,
            "history_synced_at": None,
            "deleted_note": None,
        }
        _sync_manual_occurrence_link(raw, line_id, occurrence_id, audit_ws.id)
        raw["updated_at"] = _utcnow()
        write_json_atomic(plan_store._assessment_path(plan_ws, int(year)), raw)
        plan_store._append_changes(
            plan_ws,
            int(year),
            [
                plan_store._make_change(
                    actor=actor,
                    source=source,
                    entity_type="plan_line",
                    entity_id=key,
                    field="linked_workspace_id",
                    from_value=None,
                    to_value=audit_ws.id,
                    reason=f"Started engagement '{audit_ws.name}'",
                )
            ],
        )
        plan_ws.save()


def _refuse_existing_link(rec: dict | None, workspace_id: str) -> None:
    """A plan item links to one engagement; replacing it is an unlink first."""
    linked = (rec or {}).get("workspace_id")
    if linked and str(linked) != str(workspace_id):
        raise WorkspaceError(
            f"This plan item is already linked to engagement "
            f"'{(rec or {}).get('workspace_name') or linked}'. Unlink it first."
        )


def _extract_target(extract: dict | None) -> tuple[str, int, str] | None:
    src = (extract or {}).get("source") or {}
    plan_ws_id = str(src.get("plan_workspace_id") or "").strip()
    line_id = str(src.get("line_id") or "").strip()
    if not plan_ws_id or src.get("year") is None or not line_id:
        return None
    return plan_ws_id, int(src["year"]), _target_key(line_id, src.get("occurrence_id"))


def _linked_elsewhere(audit_ws: Workspace, plan_ws: Workspace, year: int, key: str, principal) -> str | None:
    """The plan item this audit is still linked to, when it is not ``key``.

    An audit carries one risk extract, so it can stand for one plan item. An
    extract whose link has since been removed or replaced no longer counts.
    """
    target = _extract_target(read_risk_extract(audit_ws))
    if target is None or target == (plan_ws.id, int(year), key):
        return None
    other_plan_id, other_year, other_key = target
    try:
        other_plan = (
            plan_ws
            if other_plan_id == plan_ws.id
            else open_workspace(principal, other_plan_id, expected_kind=AUDIT_PLAN_WORKSPACE_KIND)
        )
        raw = plan_store._load_raw(other_plan, other_year)
    except WorkspaceError:
        return None
    rec = (raw.get("line_links") or {}).get(other_key) or {}
    if str(rec.get("workspace_id") or "") != audit_ws.id:
        return None
    return f"{other_plan.name} ({other_year})"


def link_engagement(
    plan_ws: Workspace,
    year: int,
    line_id: str,
    *,
    workspace_id: str,
    occurrence_id: str | None = None,
    actor: str = "person",
    source: str = "person",
    principal=None,
) -> dict:
    """Link an existing audit workspace to a plan line (or occurrence) and file the extract (§4.7)."""
    computed = plan_store.get_assessment(plan_ws, int(year))
    line, occ = _find_line_and_occurrence(computed, line_id, occurrence_id)

    if occ is None and line.get("frequency", "one_off") != "one_off":
        raise WorkspaceError(
            "Frequency-based plan lines are linked per occurrence; specify occurrence_id."
        )
    if (occ or line).get("status") == "cancelled":
        raise WorkspaceError("Cannot link an engagement to a cancelled plan item.")

    owner_principal = principal if principal is not None else auth.current_principal()
    audit_ws = open_workspace(owner_principal, str(workspace_id).strip(), expected_kind=DEFAULT_WORKSPACE_KIND)

    key = _target_key(line_id, occurrence_id)
    elsewhere = _linked_elsewhere(audit_ws, plan_ws, int(year), key, owner_principal)
    if elsewhere:
        raise WorkspaceError(
            f"Engagement '{audit_ws.name}' is already linked to a plan item in {elsewhere}. "
            "Unlink it there first."
        )
    extract = build_risk_extract(plan_ws, int(year), line_id, occurrence_id=occurrence_id)

    with meth_mod.plan_write(plan_ws):
        raw = plan_store._load_raw(plan_ws, int(year))
        links = raw.setdefault("line_links", {})
        prev = links.get(key) or {}
        _refuse_existing_link(prev, audit_ws.id)
        links[key] = {
            "workspace_id": audit_ws.id,
            "workspace_name": audit_ws.name,
            "linked_at": _utcnow(),
            "linked_by": actor,
            "status_override": None,
            "outside_opinion": None,
            "outside_reason": None,
            "outside_completed_at": None,
            "outside_completed_by": None,
            "history_synced_opinion": None,
            "history_synced_at": None,
            "deleted_note": None,
        }
        _sync_manual_occurrence_link(raw, line_id, occurrence_id, audit_ws.id)
        raw["updated_at"] = _utcnow()
        write_json_atomic(plan_store._assessment_path(plan_ws, int(year)), raw)
        plan_store._append_changes(
            plan_ws,
            int(year),
            [
                plan_store._make_change(
                    actor=actor,
                    source=source,
                    entity_type="plan_line",
                    entity_id=key,
                    field="linked_workspace_id",
                    from_value=prev.get("workspace_id"),
                    to_value=audit_ws.id,
                    reason=f"Linked existing engagement '{audit_ws.name}'",
                )
            ],
        )
        plan_ws.save()
    write_risk_extract(audit_ws, extract)

    return {
        "workspace": audit_ws.summary(),
        "extract": extract,
        "dashboard": get_dashboard(plan_ws, int(year), actor=owner_principal),
    }


def unlink_engagement(
    plan_ws: Workspace,
    year: int,
    line_id: str,
    *,
    occurrence_id: str | None = None,
    reason: str = "",
    actor: str = "person",
    source: str = "person",
    principal=None,
) -> dict:
    """Remove the link from a plan line/occurrence (and clear the audit's extract if accessible)."""
    computed = plan_store.get_assessment(plan_ws, int(year))
    _find_line_and_occurrence(computed, line_id, occurrence_id)
    key = _target_key(line_id, occurrence_id)
    owner_principal = principal if principal is not None else auth.current_principal()

    old_ws_id: str | None = None
    with meth_mod.plan_write(plan_ws):
        raw = plan_store._load_raw(plan_ws, int(year))
        links = raw.setdefault("line_links", {})
        prev = links.pop(key, None)
        if prev is None:
            raise WorkspaceError("This plan item is not linked to an engagement.")
        old_ws_id = prev.get("workspace_id")
        _sync_manual_occurrence_link(raw, line_id, occurrence_id, None)
        raw["updated_at"] = _utcnow()
        write_json_atomic(plan_store._assessment_path(plan_ws, int(year)), raw)
        plan_store._append_changes(
            plan_ws,
            int(year),
            [
                plan_store._make_change(
                    actor=actor,
                    source=source,
                    entity_type="plan_line",
                    entity_id=key,
                    field="linked_workspace_id",
                    from_value=old_ws_id,
                    to_value=None,
                    reason=str(reason or "").strip() or "Unlinked engagement",
                )
            ],
        )
        plan_ws.save()

    if old_ws_id:
        try:
            audit_ws = open_workspace(owner_principal, old_ws_id, expected_kind=DEFAULT_WORKSPACE_KIND)
            path = _extract_path(audit_ws)
            names_this_item = _extract_target(read_risk_extract(audit_ws)) == (
                plan_ws.id, int(year), key,
            )
            if path.is_file() and names_this_item:
                with workspace_write_lock(audit_ws.root):
                    path.unlink(missing_ok=True)
                    audit_ws.save()
        except WorkspaceError:
            pass

    return get_dashboard(plan_ws, int(year), actor=owner_principal)


def complete_outside_app(
    plan_ws: Workspace,
    year: int,
    line_id: str,
    *,
    opinion: str,
    reason: str,
    occurrence_id: str | None = None,
    actor: str = "person",
    source: str = "person",
    principal=None,
) -> dict:
    """Mark a plan line (or occurrence) as completed outside the app with opinion & reason (§4.7).

    Writes an audit-history entry for every covered unit for this year and logs it.
    """
    computed = plan_store.get_assessment(plan_ws, int(year))
    line, occ = _find_line_and_occurrence(computed, line_id, occurrence_id)
    if occ is None and line.get("frequency", "one_off") != "one_off":
        raise WorkspaceError(
            "Frequency-based plan lines are completed per occurrence; specify occurrence_id."
        )
    if (occ or line).get("status") == "cancelled":
        raise WorkspaceError("Cannot mark a cancelled plan item as completed.")

    meth = computed["methodology"]
    valid_opinions = list(meth.get("opinions") or [])
    if not str(opinion or "").strip():
        raise WorkspaceError(
            "An audit opinion is required when marking a line completed outside the app "
            f"({meth_mod.NOT_RATED} for an engagement that issues none)."
        )
    opinion_clean = meth_mod.canonical_opinion(valid_opinions, opinion)
    if opinion_clean is None:
        raise WorkspaceError(
            f"Opinion '{str(opinion).strip()}' is not in the methodology opinion scale: "
            f"{', '.join([*valid_opinions, meth_mod.NOT_RATED])}."
        )

    reason_clean = str(reason or "").strip()
    if not reason_clean:
        raise WorkspaceError("A reason is required when marking a line completed outside the app.")

    key = _target_key(line_id, occurrence_id)
    eng_label = str(occ["label"]) if occ else str(line.get("title") or "")
    unit_ids = [str(u) for u in (line.get("unit_ids") or [])]

    with meth_mod.plan_write(plan_ws):
        raw = plan_store._load_raw(plan_ws, int(year))
        links = raw.setdefault("line_links", {})
        rec = dict(links.get(key) or {})
        rec.update({
            "status_override": "completed_outside",
            "outside_opinion": opinion_clean,
            "outside_reason": reason_clean,
            "outside_completed_at": _utcnow(),
            "outside_completed_by": actor,
            "history_synced_opinion": opinion_clean,
            "history_synced_at": _utcnow(),
            "deleted_note": None,
        })
        links[key] = rec

        changes = [
            plan_store._make_change(
                actor=actor,
                source=source,
                entity_type="plan_line",
                entity_id=key,
                field="status",
                from_value=None,
                to_value=f"completed_outside ({opinion_clean})",
                reason=reason_clean,
            )
        ]
        # Write audit history entries for covered units
        _upsert_history_entries(
            raw,
            year=int(year),
            unit_ids=unit_ids,
            opinion=opinion_clean,
            engagement=eng_label,
            actor=actor,
            source=source,
            reason=f"Completed outside the app ({reason_clean})",
            changes=changes,
        )

        raw["updated_at"] = _utcnow()
        write_json_atomic(plan_store._assessment_path(plan_ws, int(year)), raw)
        plan_store._append_changes(plan_ws, int(year), changes)
        plan_ws.save()

    owner_principal = principal if principal is not None else auth.current_principal()
    return get_dashboard(plan_ws, int(year), actor=owner_principal)


def on_audit_workspace_deleted(audit_ws: Workspace, *, actor=None) -> None:
    """When a linked audit workspace is deleted, return its plan line to Not started with a note (§4.7)."""
    extract = read_risk_extract(audit_ws)
    if not extract:
        return
    src = extract.get("source") or {}
    plan_ws_id = str(src.get("plan_workspace_id") or "").strip()
    year = src.get("year")
    line_id = str(src.get("line_id") or "").strip()
    occ_id = src.get("occurrence_id")
    if not plan_ws_id or year is None or not line_id:
        return

    principal = actor if actor is not None else auth.current_principal()
    try:
        plan_ws = open_workspace(principal, plan_ws_id, expected_kind=AUDIT_PLAN_WORKSPACE_KIND)
    except WorkspaceError:
        return

    key = _target_key(line_id, occ_id)
    note = f"Linked audit workspace '{audit_ws.name}' was deleted."
    try:
        with meth_mod.plan_write(plan_ws):
            raw = plan_store._load_raw(plan_ws, int(year))
            links = raw.setdefault("line_links", {})
            rec = links.get(key)
            if not rec or rec.get("workspace_id") != audit_ws.id:
                return
            rec["workspace_id"] = None
            rec["deleted_note"] = note
            _sync_manual_occurrence_link(raw, line_id, occ_id, None)
            raw["updated_at"] = _utcnow()
            write_json_atomic(plan_store._assessment_path(plan_ws, int(year)), raw)
            plan_store._append_changes(
                plan_ws,
                int(year),
                [
                    plan_store._make_change(
                        actor="person",
                        source="person",
                        entity_type="plan_line",
                        entity_id=key,
                        field="linked_workspace_id",
                        from_value=audit_ws.id,
                        to_value=None,
                        reason=note,
                    )
                ],
            )
            plan_ws.save()
    except WorkspaceError:
        pass


# ------------------------------------------- status derivation & history sync
def _upsert_history_entries(
    raw: dict,
    *,
    year: int,
    unit_ids: list[str],
    opinion: str,
    engagement: str,
    actor: str,
    source: str = "person",
    reason: str,
    changes: list[dict],
) -> None:
    history = raw.setdefault("history", [])
    known_units = {str(u["id"]) for u in raw.get("units") or []}
    for uid in unit_ids:
        if uid not in known_units:
            continue
        existing = next(
            (h for h in history if str(h.get("unit_id")) == uid and int(h.get("year") or 0) == int(year)),
            None,
        )
        if existing is not None:
            old_op = existing.get("opinion")
            if old_op == opinion and existing.get("engagement") == engagement:
                continue
            existing["opinion"] = opinion
            existing["engagement"] = engagement
            changes.append(
                plan_store._make_change(
                    actor=actor,
                    source=source,
                    entity_type="history",
                    entity_id=uid,
                    field=f"year.{year}",
                    from_value=old_op,
                    to_value=opinion,
                    reason=reason,
                )
            )
        else:
            history.append({
                "id": plan_store._new_id("hist"),
                "unit_id": uid,
                "year": int(year),
                "opinion": opinion,
                "engagement": engagement,
            })
            changes.append(
                plan_store._make_change(
                    actor=actor,
                    source=source,
                    entity_type="history",
                    entity_id=uid,
                    field=f"year.{year}",
                    from_value=None,
                    to_value=opinion,
                    reason=reason,
                )
            )


def _match_methodology_opinion(raw_rating: str | None, opinions: list[str]) -> str | None:
    """The methodology's own spelling of ``raw_rating``, or None when it is off the scale.

    With no opinion scale declared any stated rating stands.
    """
    return meth_mod.canonical_opinion(opinions, raw_rating) or None


def _linked_audit_facts(audit_ws: Workspace) -> dict:
    """What a plan reads off a linked audit, cached until a file under it changes."""

    def compute() -> dict:
        payload = engagement_progress.engagement_status_payload(audit_ws)
        phases = {str(p.get("id")): p for p in (payload.get("phases") or [])}
        from ..agent import capabilities as audit_capabilities

        verified = audit_capabilities.REGISTRY.get("audit.verified").readiness(audit_ws, {})
        return {
            "planning_complete": bool((phases.get("planning") or {}).get("complete")),
            "fieldwork_complete": bool((phases.get("fieldwork") or {}).get("complete")),
            "verified": verified.state == "satisfied",
            "stated_rating": report_mod.stated_rating(audit_ws),
        }

    return dict(projection_cache.cached(audit_ws.root, "plan_link_status", compute))


def derive_audit_status(
    linked_ws_id: str,
    *,
    workspace_name_hint: str = "",
    actor=None,
    methodology_opinions: list[str] | None = None,
) -> dict:
    """Derive a linked audit workspace's execution status without ever guessing (§4.7).

    Returns ``{status, workspace_name, audit_rating, verified, deleted, inaccessible, note}``.
    """
    principal = actor if actor is not None else auth.current_principal()
    row = registry.resolve_ref(principal.user_id, linked_ws_id)
    if row is None:
        # Also check whether the workspace exists under another owner (access denied vs deleted)
        any_row = registry.find(linked_ws_id)
        if any_row is not None and not registry.accessible(principal, any_row):
            return {
                "status": "inaccessible",
                "workspace_name": workspace_name_hint or linked_ws_id,
                "audit_rating": None,
                "verified": False,
                "deleted": False,
                "inaccessible": True,
                "note": "You do not have access to open the linked audit workspace.",
            }
        return {
            "status": "not_started",
            "workspace_name": workspace_name_hint or linked_ws_id,
            "audit_rating": None,
            "verified": False,
            "deleted": True,
            "inaccessible": False,
            "note": f"Linked audit workspace '{workspace_name_hint or linked_ws_id}' was deleted.",
        }

    if not registry.accessible(principal, row):
        return {
            "status": "inaccessible",
            "workspace_name": workspace_name_hint or row.get("name") or linked_ws_id,
            "audit_rating": None,
            "verified": False,
            "deleted": False,
            "inaccessible": True,
            "note": "You do not have access to open the linked audit workspace.",
        }

    try:
        audit_ws = open_workspace(principal, linked_ws_id, expected_kind=DEFAULT_WORKSPACE_KIND)
    except WorkspaceError:
        return {
            "status": "not_started",
            "workspace_name": workspace_name_hint or linked_ws_id,
            "audit_rating": None,
            "verified": False,
            "deleted": True,
            "inaccessible": False,
            "note": f"Linked audit workspace '{workspace_name_hint or linked_ws_id}' was deleted.",
        }

    facts = _linked_audit_facts(audit_ws)
    planning_complete = facts["planning_complete"]
    fieldwork_complete = facts["fieldwork_complete"]
    is_verified = facts["verified"]
    stated = str(facts["stated_rating"] or "").strip() or None
    matched = _match_methodology_opinion(stated, list(methodology_opinions or []))
    # Shown as the report states it; written to audit history only when it is
    # an opinion on the methodology's scale.
    rating = matched or stated
    note = None
    if stated and matched is None:
        note = (
            f"The report states '{stated}', which is not an opinion on this "
            "methodology's scale; audit history is not updated from it."
        )

    if is_verified and rating:
        status = "completed"
    elif fieldwork_complete:
        status = "reporting"
    elif planning_complete:
        status = "fieldwork"
    else:
        status = "planning"

    return {
        "status": status,
        "workspace_name": audit_ws.name,
        "audit_rating": rating,
        "history_opinion": matched,
        "verified": is_verified,
        "deleted": False,
        "inaccessible": False,
        "note": note,
    }


def _enrich_target_status(
    *,
    target_key: str,
    base_status: str,
    link_rec: dict | None,
    due_date_iso: str | None,
    today: date,
    actor=None,
    methodology_opinions: list[str] | None = None,
    pending_history_syncs: list[dict] | None = None,
    unit_ids: list[str] | None = None,
    engagement_label: str = "",
) -> dict:
    """Resolve the live execution state for one one-off line or one occurrence."""
    rec = link_rec or {}
    if base_status == "cancelled":
        return {
            "execution_status": "cancelled",
            "linked_workspace_id": rec.get("workspace_id"),
            "linked_workspace_name": rec.get("workspace_name"),
            "audit_rating": None,
            "overdue": False,
            "status_note": None,
            "outside_opinion": None,
            "outside_reason": None,
            "deleted_note": None,
        }

    if rec.get("status_override") == "completed_outside":
        return {
            "execution_status": "completed_outside",
            "linked_workspace_id": rec.get("workspace_id"),
            "linked_workspace_name": rec.get("workspace_name"),
            "audit_rating": rec.get("outside_opinion"),
            "overdue": False,
            "status_note": rec.get("outside_reason"),
            "outside_opinion": rec.get("outside_opinion"),
            "outside_reason": rec.get("outside_reason"),
            "deleted_note": None,
        }

    linked_ws_id = rec.get("workspace_id")
    if linked_ws_id:
        derived = derive_audit_status(
            str(linked_ws_id),
            workspace_name_hint=str(rec.get("workspace_name") or ""),
            actor=actor,
            methodology_opinions=methodology_opinions,
        )
        status = derived["status"]
        overdue = _is_overdue(due_date_iso, status, today)
        history_opinion = derived.get("history_opinion")
        if (
            status == "completed"
            and history_opinion
            and pending_history_syncs is not None
            and rec.get("history_synced_opinion") != history_opinion
        ):
            pending_history_syncs.append({
                "key": target_key,
                "workspace_id": str(linked_ws_id),
                "workspace_name": derived["workspace_name"],
                "opinion": history_opinion,
                "unit_ids": list(unit_ids or []),
                "engagement": engagement_label or derived["workspace_name"],
            })
        return {
            "execution_status": status,
            "linked_workspace_id": None if derived["deleted"] else str(linked_ws_id),
            "linked_workspace_name": None if derived["deleted"] else derived["workspace_name"],
            "audit_rating": derived["audit_rating"],
            "overdue": overdue,
            "status_note": derived["note"],
            "outside_opinion": None,
            "outside_reason": None,
            "deleted_note": derived["note"] if derived["deleted"] else None,
        }

    overdue = _is_overdue(due_date_iso, "not_started", today)
    return {
        "execution_status": "not_started",
        "linked_workspace_id": None,
        "linked_workspace_name": None,
        "audit_rating": None,
        "overdue": overdue,
        "status_note": rec.get("deleted_note"),
        "outside_opinion": None,
        "outside_reason": None,
        "deleted_note": rec.get("deleted_note"),
    }


def _is_overdue(due_date_iso: str | None, status: str, today: date) -> bool:
    if not due_date_iso or status in COMPLETED_STATUSES or status == "cancelled":
        return False
    try:
        return date.fromisoformat(str(due_date_iso)) < today
    except ValueError:
        return False


def _persist_history_syncs(plan_ws: Workspace, year: int, syncs: list[dict]) -> bool:
    if not syncs:
        return False
    with meth_mod.plan_write(plan_ws):
        raw = plan_store._load_raw(plan_ws, int(year))
        links = raw.setdefault("line_links", {})
        changes: list[dict] = []
        touched = False
        for item in syncs:
            key = item["key"]
            rec = links.get(key)
            if not rec or rec.get("history_synced_opinion") == item["opinion"]:
                continue
            _upsert_history_entries(
                raw,
                year=int(year),
                unit_ids=item["unit_ids"],
                opinion=item["opinion"],
                engagement=item["engagement"],
                actor=f"engagement:{item['workspace_id']}",
                reason=f"Completed engagement '{item['workspace_name']}' rated {item['opinion']}",
                changes=changes,
            )
            rec["history_synced_opinion"] = item["opinion"]
            rec["history_synced_at"] = _utcnow()
            touched = True
        if changes or touched:
            raw["updated_at"] = _utcnow()
            write_json_atomic(plan_store._assessment_path(plan_ws, int(year)), raw)
            if changes:
                plan_store._append_changes(plan_ws, int(year), changes)
            plan_ws.save()
        return bool(changes)


def _summarize_frequency_line(enriched_occurrences: list[dict]) -> tuple[str, str, int, int, int]:
    """Return ``(line_status, summary_text, active_total, completed_count, overdue_count)``."""
    active = [o for o in enriched_occurrences if o["execution_status"] != "cancelled"]
    if not active:
        return "cancelled", "All occurrences cancelled", 0, 0, 0
    completed = sum(1 for o in active if o["execution_status"] in COMPLETED_STATUSES)
    overdue = sum(1 for o in active if o.get("overdue"))
    in_flight = [
        o["execution_status"]
        for o in active
        if o["execution_status"] in ("planning", "fieldwork", "reporting", "inaccessible")
    ]

    summary = f"{completed} of {len(active)} completed"
    if overdue:
        summary += f", {overdue} overdue"

    if completed == len(active):
        status = "completed"
    elif "reporting" in in_flight:
        status = "reporting"
    elif "fieldwork" in in_flight:
        status = "fieldwork"
    elif "planning" in in_flight or completed > 0:
        # Some occurrences done and the rest not yet begun: the line is under
        # way, and "planning" is the earliest in-progress state it can show.
        status = "planning"
    elif "inaccessible" in in_flight:
        status = "inaccessible"
    else:
        status = "not_started"
    return status, summary, len(active), completed, overdue


# ------------------------------------------------------------ Plan Dashboard
def get_dashboard(
    plan_ws: Workspace,
    year: int,
    *,
    actor=None,
    sync_history: bool = True,
    today: date | None = None,
) -> dict:
    """Build the full Phase 5 Plan Dashboard for an assessment year (§4.7, §7)."""
    today_val = today or date.today()
    raw = plan_store._load_raw(plan_ws, int(year))
    computed = plan_store.get_assessment(plan_ws, int(year))
    meth = computed["methodology"]
    opinions = list(meth.get("opinions") or [])
    ratings_meta = list(meth.get("ratings") or [])
    rating_ids = [str(r["id"]) for r in ratings_meta]
    line_links = dict(raw.get("line_links") or {})

    pending_syncs: list[dict] = []
    unit_by_id = {str(u["id"]): u for u in computed.get("units") or []}

    enriched_lines: list[dict] = []
    overdue_occurrences_total = 0

    for line in computed.get("plan_lines") or []:
        line_id = str(line["id"])
        unit_ids = [str(u) for u in (line.get("unit_ids") or [])]
        business_groups = sorted(
            {
                str(unit_by_id[uid].get("business_group") or "Unassigned")
                for uid in unit_ids
                if uid in unit_by_id
            }
        )
        freq = str(line.get("frequency") or "one_off")
        if freq != "one_off" and line.get("occurrences"):
            enriched_occs: list[dict] = []
            for occ in line["occurrences"]:
                occ_id = str(occ["id"])
                occ_state = _enrich_target_status(
                    target_key=occ_id,
                    base_status=str(occ.get("status") or "planned"),
                    link_rec=line_links.get(occ_id),
                    due_date_iso=occ.get("due_date"),
                    today=today_val,
                    actor=actor,
                    methodology_opinions=opinions,
                    pending_history_syncs=pending_syncs if sync_history else None,
                    unit_ids=unit_ids,
                    engagement_label=str(occ.get("label") or line.get("title") or ""),
                )
                enriched_occs.append({**occ, **occ_state})
            (
                agg_status,
                progress_summary,
                occ_active,
                occ_completed,
                occ_overdue,
            ) = _summarize_frequency_line(enriched_occs)
            if line.get("status") == "cancelled":
                agg_status = "cancelled"
            overdue_occurrences_total += occ_overdue
            enriched_lines.append({
                **line,
                "business_groups": business_groups,
                "execution_status": agg_status,
                "progress_summary": progress_summary,
                "occurrences": enriched_occs,
                "occurrences_total": occ_active,
                "occurrences_completed": occ_completed,
                "occurrences_overdue": occ_overdue,
                "linked_workspace_id": None,
                "linked_workspace_name": None,
                "audit_rating": None,
                "overdue": occ_overdue > 0,
                "status_note": None,
                "outside_opinion": None,
                "outside_reason": None,
                "deleted_note": None,
            })
        else:
            state = _enrich_target_status(
                target_key=line_id,
                base_status=str(line.get("status") or "planned"),
                link_rec=line_links.get(line_id),
                due_date_iso=None,
                today=today_val,
                actor=actor,
                methodology_opinions=opinions,
                pending_history_syncs=pending_syncs if sync_history else None,
                unit_ids=unit_ids,
                engagement_label=str(line.get("title") or ""),
            )
            enriched_lines.append({
                **line,
                "business_groups": business_groups,
                **state,
                "progress_summary": None,
                "occurrences_total": 0,
                "occurrences_completed": 0,
                "occurrences_overdue": 0,
            })

    # If any newly completed engagement synced audit history, persist and re-read
    # computed units so the dashboard's history & coverage stay in lockstep.
    history_synced = False
    if sync_history and pending_syncs:
        try:
            history_synced = _persist_history_syncs(plan_ws, int(year), pending_syncs)
        except WorkspaceConflict:
            # Another writer moved the plan since it was read. The sync is
            # idempotent and the next read files it; a read must not fail.
            history_synced = False
        if history_synced:
            computed = plan_store.get_assessment(plan_ws, int(year))

    # --- Headline status counts ---
    status_counts = {s: 0 for s in EXECUTION_STATUSES}
    active_lines = [l for l in enriched_lines if l["execution_status"] != "cancelled"]
    for line in enriched_lines:
        st = line["execution_status"]
        status_counts[st] = status_counts.get(st, 0) + 1
    status_counts["deferred"] = len(computed.get("deferrals") or [])

    completed_total = status_counts["completed"] + status_counts["completed_outside"]
    headline = {
        "planned_lines": len(active_lines),
        "completed_total": completed_total,
        "overdue_occurrences": overdue_occurrences_total,
        **status_counts,
    }

    # --- Split by risk rating ---
    by_rating: list[dict] = []
    for rid in [*rating_ids, "unrated"]:
        label = next((r["label"] for r in ratings_meta if str(r["id"]) == rid), "Unrated")
        bucket = [
            l for l in active_lines
            if (l.get("rating") or "unrated") == rid
        ]
        if rid == "unrated" and not bucket:
            continue
        counts = {s: 0 for s in EXECUTION_STATUSES}
        for l in bucket:
            counts[l["execution_status"]] = counts.get(l["execution_status"], 0) + 1
        by_rating.append({
            "rating": None if rid == "unrated" else rid,
            "label": label,
            "total": len(bucket),
            "completed": counts["completed"] + counts["completed_outside"],
            "in_progress": counts["planning"] + counts["fieldwork"] + counts["reporting"],
            "not_started": counts["not_started"],
            "status_counts": counts,
        })

    # --- Split by origin & by type ---
    by_origin: list[dict] = []
    for origin_id, origin_label in (("due", "Due (risk-based)"), ("scoped_in", "Scoped in"), ("other", "Other")):
        bucket = [l for l in active_lines if l.get("origin") == origin_id]
        by_origin.append({
            "origin": origin_id,
            "label": origin_label,
            "total": len(bucket),
            "completed": sum(1 for l in bucket if l["execution_status"] in COMPLETED_STATUSES),
            "share": round(len(bucket) / len(active_lines), 4) if active_lines else 0.0,
        })

    type_buckets: dict[str, list[dict]] = {}
    for l in active_lines:
        t = str(l.get("type") or "Unspecified")
        type_buckets.setdefault(t, []).append(l)
    by_type = [
        {
            "type": t,
            "total": len(bucket),
            "completed": sum(1 for l in bucket if l["execution_status"] in COMPLETED_STATUSES),
            "share": round(len(bucket) / len(active_lines), 4) if active_lines else 0.0,
        }
        for t, bucket in sorted(type_buckets.items(), key=lambda kv: (-len(kv[1]), kv[0].lower()))
    ]

    # --- Coverage & heat list by business group ---
    completed_unit_ids: set[str] = set()
    completed_comparisons: list[dict] = []
    highest_rating_id = rating_ids[0] if rating_ids else None
    lowest_rating_id = rating_ids[-1] if rating_ids else None
    top_opinion = opinions[0].casefold() if opinions else "satisfactory"
    bottom_opinion = opinions[-1].casefold() if opinions else "unsatisfactory"

    for line in enriched_lines:
        if line["execution_status"] in COMPLETED_STATUSES and line.get("audit_rating"):
            for uid in line.get("unit_ids") or []:
                completed_unit_ids.add(str(uid))
                u = unit_by_id.get(str(uid))
                if not u:
                    continue
                u_rat = u.get("final_rating")
                a_op = str(line["audit_rating"])
                contrast: str | None = None
                if highest_rating_id and u_rat == highest_rating_id and a_op.casefold() == top_opinion:
                    contrast = "high_risk_satisfactory"
                elif lowest_rating_id and u_rat == lowest_rating_id and a_op.casefold() == bottom_opinion:
                    contrast = "low_risk_unsatisfactory"
                completed_comparisons.append({
                    "unit_id": uid,
                    "unit_name": u["name"],
                    "business_group": u.get("business_group") or "Unassigned",
                    "engagement": line["title"],
                    "line_id": line["id"],
                    "linked_workspace_id": line.get("linked_workspace_id"),
                    "risk_rating": u_rat,
                    "audit_opinion": a_op,
                    "completed_mode": line["execution_status"],
                    "contrast": contrast,
                })

    group_heat: dict[str, dict] = {}
    for u in computed.get("units") or []:
        if not u.get("in_scope", True):
            continue
        bg = str(u.get("business_group") or "Unassigned")
        row = group_heat.setdefault(
            bg,
            {
                "business_group": bg,
                "total": 0,
                "rating_counts": {rid: 0 for rid in rating_ids},
                "planned": 0,
                "covered_last_year": 0,
                "subsequent": 0,
                "due": 0,
                "completed_units": 0,
            },
        )
        row["total"] += 1
        fr = u.get("final_rating")
        if fr in row["rating_counts"]:
            row["rating_counts"][fr] += 1
        cov = str(u.get("coverage") or "subsequent")
        if cov in ("planned", "covered_last_year", "subsequent"):
            row[cov] += 1
        if u.get("due"):
            row["due"] += 1
        if str(u["id"]) in completed_unit_ids:
            row["completed_units"] += 1

    heat_list = sorted(
        group_heat.values(),
        key=lambda r: (
            -(r["rating_counts"].get(highest_rating_id, 0) if highest_rating_id else 0),
            -r["total"],
            r["business_group"].lower(),
        ),
    )

    return {
        "year": int(year),
        "locked": bool(computed.get("locked")),
        "history_synced": history_synced,
        "headline": headline,
        "by_rating": by_rating,
        "by_origin": by_origin,
        "by_type": by_type,
        "approved_baseline": computed.get("approved_plan_snapshot"),
        "amendments": computed.get("amendments") or [],
        "coverage": computed["summary"]["coverage_counts"],
        "heat_list": heat_list,
        "completed_vs_risk": completed_comparisons,
        "plan_lines": enriched_lines,
        "deferrals": computed.get("deferrals") or [],
    }


def latest_year_progress(plan_ws: Workspace, *, actor=None) -> dict[str, int] | None:
    """Cheap progress counters for the Home page audit-plan card (§7)."""
    years = plan_store.list_years(plan_ws)
    if not years:
        return None
    latest = years[0]
    try:
        dash = get_dashboard(plan_ws, latest, actor=actor, sync_history=False)
        return {
            "completed_lines": int(dash["headline"]["completed_total"]),
            "planned_lines": int(dash["headline"]["planned_lines"]),
            "overdue_occurrences": int(dash["headline"]["overdue_occurrences"]),
        }
    except Exception:
        return None
