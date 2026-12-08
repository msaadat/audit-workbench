"""Yearly assessment storage: units, scores, overrides, audit history, drivers,
plan lines, deferrals, post-approval amendments, carry-forward, lock/unlock,
methodology version upgrades, and structured change log.

Files live under ``Plan/assessments/<year>/`` inside an ``audit_plan`` workspace:
  - ``assessment.json`` — raw editable inputs & manual plan decisions
  - ``changelog.json``  — append-only change log

Every write runs under :func:`methodology.plan_write` — the workspace writer
lock plus a revision check made before anything is written — and calls
``workspace.save()`` so the revision / ETag advances with every mutation.
"""

from __future__ import annotations

import copy
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..workspaces import (
    Workspace,
    WorkspaceError,
    slugify,
    write_json_atomic,
)
from . import engine, methodology as meth_mod

ASSESSMENTS_DIRNAME = "assessments"
ASSESSMENT_FILENAME = "assessment.json"
CHANGELOG_FILENAME = "changelog.json"

PLAN_LINE_ORIGINS = ("scoped_in", "other")
PLAN_FREQUENCIES = ("one_off", "monthly", "quarterly", "semi_annual", "custom")
CHANGE_SOURCES = ("import", "carried_forward", "person", "model")


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


def _assessments_root(workspace: Workspace) -> Path:
    return workspace.root / meth_mod.PLAN_DIRNAME / ASSESSMENTS_DIRNAME


def _year_dir(workspace: Workspace, year: int) -> Path:
    yr = _validate_year(year)
    return _assessments_root(workspace) / str(yr)


def _assessment_path(workspace: Workspace, year: int) -> Path:
    return _year_dir(workspace, year) / ASSESSMENT_FILENAME


def _changelog_path(workspace: Workspace, year: int) -> Path:
    return _year_dir(workspace, year) / CHANGELOG_FILENAME


def _validate_year(year: Any) -> int:
    try:
        yr = int(year)
    except (TypeError, ValueError) as error:
        raise WorkspaceError(f"Invalid assessment year '{year}'.") from error
    if yr < 1900 or yr > 2200:
        raise WorkspaceError(f"Assessment year {yr} is out of range (1900–2200).")
    return yr


def _load_raw(workspace: Workspace, year: int) -> dict:
    path = _assessment_path(workspace, year)
    if not path.is_file():
        raise WorkspaceError(f"Assessment for year {year} not found.")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise WorkspaceError(f"Assessment {year} is unreadable: {error}") from error


def _load_changelog(workspace: Workspace, year: int) -> list[dict]:
    path = _changelog_path(workspace, year)
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return list(data.get("entries") or []) if isinstance(data, dict) else []
    except (OSError, json.JSONDecodeError):
        return []


def _append_changes(
    workspace: Workspace, year: int, new_entries: list[dict]
) -> None:
    if not new_entries:
        return
    existing = _load_changelog(workspace, year)
    existing.extend(new_entries)
    write_json_atomic(_changelog_path(workspace, year), {"entries": existing})


def _make_change(
    *,
    actor: str | None,
    source: str,
    entity_type: str,
    entity_id: str,
    field: str,
    from_value: Any,
    to_value: Any,
    reason: str = "",
) -> dict:
    return {
        "id": _new_id("chg"),
        "at": _utcnow(),
        "actor": actor or "auditor",
        "source": source if source in CHANGE_SOURCES else "person",
        "entity_type": entity_type,
        "entity_id": str(entity_id),
        "field": field,
        "from_value": from_value,
        "to_value": to_value,
        "reason": str(reason or "").strip(),
    }


def _record_amendment(
    assessment: dict,
    *,
    actor: str | None,
    action: str,
    target_id: str,
    target_title: str,
    reason: str,
    detail: dict | None = None,
) -> None:
    if not assessment.get("locked"):
        return
    assessment.setdefault("amendments", []).append({
        "id": _new_id("amd"),
        "at": _utcnow(),
        "actor": actor or "auditor",
        "action": action,
        "target_id": str(target_id),
        "target_title": str(target_title),
        "reason": str(reason or "").strip(),
        "detail": detail or {},
    })


def _require_unlocked(assessment: dict, action: str = "edit") -> None:
    if assessment.get("locked"):
        raise WorkspaceError(
            f"Assessment {assessment['year']} is locked; cannot {action}. "
            "Unlock the year first (or amend the plan)."
        )


def _methodology_for(workspace: Workspace, assessment: dict) -> dict:
    version = int(assessment.get("methodology_version") or 1)
    return meth_mod.load_methodology_version(workspace, version)


def _canonical_opinion(methodology: dict, value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    opinions = methodology.get("opinions") or []
    if not opinions:
        return text
    by_lower = {op.lower(): op for op in opinions}
    if text.lower() in by_lower:
        return by_lower[text.lower()]
    raise WorkspaceError(
        f"Unknown audit opinion '{text}'. Expected one of: {', '.join(opinions)}."
    )


def _validate_override(
    methodology: dict,
    computed_rating: str | None,
    override: str | None,
    justification: str,
) -> tuple[str | None, str]:
    ov = str(override or "").strip() or None
    just = str(justification or "").strip()
    if ov is None:
        return None, ""
    rule = methodology.get("override") or {}
    if not rule.get("allowed", True):
        raise WorkspaceError("Rating overrides are not allowed by this methodology.")
    rating_ids = [str(r["id"]) for r in methodology.get("ratings") or []]
    if ov not in rating_ids:
        raise WorkspaceError(
            f"Unknown override rating '{ov}'. Expected one of: {', '.join(rating_ids)}."
        )
    if rule.get("justification_required", True) and not just:
        raise WorkspaceError("Override justification is required by this methodology.")
    if rule.get("direction") == "up_only" and computed_rating in rating_ids:
        # Lower index = higher risk.
        if rating_ids.index(ov) >= rating_ids.index(computed_rating):
            raise WorkspaceError(
                f"Methodology allows upward-only overrides; cannot override "
                f"'{computed_rating}' to '{ov}'."
            )
    return ov, just


def score_problems(
    methodology: dict,
    assessment: dict,
    *,
    unit_ids: set[str] | None = None,
) -> list[dict]:
    """What the stored scores and overrides break under ``methodology``.

    A score outside its factor's scale; an override naming a rating the scale
    does not have, made where overrides are not allowed, or missing a required
    justification; and an override that lowers the computed rating under an
    upward-only policy. Each item is ``{"unit_id", "message"}``. Used wherever
    scores or the methodology they are read under move without the override
    being edited, so a policy checked once at entry cannot quietly lapse.
    """
    rule = methodology.get("override") or {}
    rating_ids = [str(r["id"]) for r in methodology.get("ratings") or []]
    factor_by_id = {f["id"]: f for f in methodology.get("factors") or []}
    names = {str(u["id"]): str(u.get("name") or u["id"]) for u in assessment.get("units") or []}
    scores = assessment.get("scores") or {}
    wanted = [uid for uid in names if unit_ids is None or uid in unit_ids]
    problems: list[dict] = []

    def add(uid: str, message: str) -> None:
        problems.append({"unit_id": uid, "message": f"{names[uid]}: {message}"})

    needs_rating = False
    for uid in wanted:
        rec = scores.get(uid) or {}
        for fid, value in (rec.get("factors") or {}).items():
            fdef = factor_by_id.get(fid)
            if fdef is None or value is None:
                continue
            if not float(fdef["scale_min"]) <= float(value) <= float(fdef["scale_max"]):
                add(uid, f"score {value} for '{fid}' is outside "
                         f"[{fdef['scale_min']}, {fdef['scale_max']}].")
        override = str(rec.get("override") or "").strip()
        if not override:
            continue
        if not rule.get("allowed", True):
            add(uid, f"override '{override}' is not allowed by this methodology.")
        elif override not in rating_ids:
            add(uid, f"override '{override}' is not a rating in this methodology.")
        else:
            if rule.get("justification_required", True) and not str(
                rec.get("override_justification") or ""
            ).strip():
                add(uid, f"override '{override}' has no justification.")
            if rule.get("direction") == "up_only":
                needs_rating = True

    if needs_rating:
        computed = engine.compute_assessment(
            methodology, {**assessment, "plan_lines": [], "deferrals": []}
        )
        for unit in computed["units"]:
            uid = unit["id"]
            if uid not in wanted:
                continue
            override = str((scores.get(uid) or {}).get("override") or "").strip()
            comp = unit["computed_rating"]
            if (
                override in rating_ids
                and comp in rating_ids
                and rating_ids.index(override) > rating_ids.index(comp)
            ):
                add(uid, f"override '{override}' is lower than the computed rating "
                         f"'{comp}', which the upward-only policy refuses.")
    return problems


def _refuse_problems(problems: list[dict], context: str) -> None:
    if not problems:
        return
    shown = "; ".join(p["message"] for p in problems[:5])
    more = f" (+{len(problems) - 5} more)" if len(problems) > 5 else ""
    raise WorkspaceError(f"{context}: {shown}{more}")


# ------------------------------------------------------------------ reads
def list_years(workspace: Workspace) -> list[int]:
    root = _assessments_root(workspace)
    if not root.is_dir():
        return []
    years: list[int] = []
    for child in root.iterdir():
        if child.is_dir() and child.name.isdigit() and (child / ASSESSMENT_FILENAME).is_file():
            years.append(int(child.name))
    years.sort(reverse=True)
    return years


def list_assessments(workspace: Workspace) -> list[dict]:
    items: list[dict] = []
    for year in list_years(workspace):
        raw = _load_raw(workspace, year)
        meth = _methodology_for(workspace, raw)
        computed = engine.compute_assessment(meth, raw)
        items.append({
            "year": year,
            "as_of": raw.get("as_of") or "",
            "methodology_version": raw.get("methodology_version"),
            "carried_from_year": raw.get("carried_from_year"),
            "locked": bool(raw.get("locked")),
            "locked_at": raw.get("locked_at"),
            "summary": computed["summary"],
        })
    return items


def workspace_card_summary(workspace: Workspace) -> dict:
    """Compact summary shown on the home page's Audit Plans list."""
    meth = meth_mod.load_methodology(workspace)
    years = list_years(workspace)
    if not years:
        return {
            "has_methodology": meth is not None,
            "methodology_version": meth.get("version") if meth else None,
            "years": [],
            "latest_year": None,
            "rating_counts": {},
            "planned_lines": 0,
            "locked": False,
        }
    latest = years[0]
    raw = _load_raw(workspace, latest)
    pinned = _methodology_for(workspace, raw)
    computed = engine.compute_assessment(pinned, raw)
    return {
        "has_methodology": meth is not None,
        "methodology_version": meth.get("version") if meth else None,
        "years": years,
        "latest_year": latest,
        "rating_counts": computed["summary"]["rating_counts"],
        "planned_lines": computed["summary"]["planned_lines"],
        "in_scope_units": computed["summary"]["in_scope_units"],
        "locked": bool(raw.get("locked")),
    }


def _changed_cells_map(workspace: Workspace, year: int) -> dict[str, list[str]]:
    """Map unit_id -> list of fields edited after carry-forward/import."""
    changed: dict[str, set[str]] = {}
    for entry in _load_changelog(workspace, year):
        if entry.get("source") == "carried_forward":
            continue
        if entry.get("entity_type") in ("unit", "score"):
            uid = str(entry.get("entity_id") or "")
            field = str(entry.get("field") or "")
            if uid and field:
                changed.setdefault(uid, set()).add(field)
    return {uid: sorted(fields) for uid, fields in changed.items()}


def get_assessment(
    workspace: Workspace, year: int, *, scenario_id: str | None = None
) -> dict:
    """Return the full computed assessment payload for one year."""
    raw = _load_raw(workspace, year)
    meth = _methodology_for(workspace, raw)
    latest_meth = meth_mod.load_methodology(workspace)
    computed = engine.compute_assessment(meth, raw, scenario_id=scenario_id)
    return {
        "year": int(raw["year"]),
        "as_of": raw.get("as_of") or "",
        "methodology_version": int(raw["methodology_version"]),
        "latest_methodology_version": int(latest_meth["version"]) if latest_meth else int(raw["methodology_version"]),
        "methodology_outdated": bool(
            latest_meth and int(latest_meth["version"]) != int(raw["methodology_version"])
        ),
        "carried_from_year": raw.get("carried_from_year"),
        "locked": bool(raw.get("locked")),
        "locked_at": raw.get("locked_at"),
        "locked_by": raw.get("locked_by"),
        "methodology": meth,
        "units": computed["units"],
        "history": list(raw.get("history") or []),
        "drivers": list(raw.get("drivers") or []),
        "plan_lines": computed["plan_lines"],
        "deferrals": computed["deferrals"],
        "approved_plan_snapshot": raw.get("approved_plan_snapshot"),
        "amendments": list(raw.get("amendments") or []),
        "summary": computed["summary"],
        "active_scenario_id": computed["active_scenario_id"],
        "cycle_years": computed["cycle_years"],
        "changed_cells": _changed_cells_map(workspace, year),
    }


def list_changes(
    workspace: Workspace,
    year: int,
    *,
    source: str | None = None,
    entity_id: str | None = None,
) -> list[dict]:
    _load_raw(workspace, year)  # verify year exists
    entries = _load_changelog(workspace, year)
    if source:
        entries = [e for e in entries if e.get("source") == source]
    if entity_id:
        entries = [e for e in entries if e.get("entity_id") == entity_id]
    return list(reversed(entries))


# -------------------------------------------------------- create / carry-forward
def create_assessment(
    workspace: Workspace,
    year: int,
    *,
    as_of: str = "",
    carry_forward_from: int | None = None,
    completion_outcomes: list[dict] | None = None,
    methodology_version: int | None = None,
    actor: str | None = None,
) -> dict:
    """Create a new yearly assessment — either blank or deterministically carried
    forward from a previous year (section 5.1).
    """
    yr = _validate_year(year)
    with meth_mod.plan_write(workspace):
        if _assessment_path(workspace, yr).is_file():
            raise WorkspaceError(f"Assessment for year {yr} already exists.")
        latest_meth = meth_mod.load_methodology(workspace)
        if latest_meth is None:
            raise WorkspaceError(
                "Define and save a methodology before creating an assessment."
            )

        units: list[dict] = []
        scores: dict[str, dict] = {}
        history: list[dict] = []
        drivers: list[dict] = []
        plan_lines: list[dict] = []
        changes: list[dict] = []
        carried_from: int | None = None

        if carry_forward_from is not None:
            src_yr = _validate_year(carry_forward_from)
            if src_yr >= yr:
                raise WorkspaceError(
                    f"Cannot carry forward from {src_yr} into {yr}; source year must be earlier."
                )
            source = _load_raw(workspace, src_yr)
            carried_from = src_yr
            pinned_version = int(
                methodology_version
                if methodology_version is not None
                else source["methodology_version"]
            )
            pinned_meth = meth_mod.load_methodology_version(workspace, pinned_version)
            if pinned_version != int(source["methodology_version"]):
                _refuse_problems(
                    score_problems(pinned_meth, source),
                    f"Cannot carry {src_yr} forward onto methodology v{pinned_version}",
                )

            units = copy.deepcopy(source.get("units") or [])
            scores = copy.deepcopy(source.get("scores") or {})
            history = copy.deepcopy(source.get("history") or [])
            drivers = copy.deepcopy(source.get("drivers") or [])

            # Carry recurring 'other' plan lines (not one-off ad hoc lines).
            for line in source.get("plan_lines") or []:
                if (
                    line.get("origin") == "other"
                    and line.get("recurring")
                    and line.get("status") != "cancelled"
                ):
                    new_id = _new_id("pl")
                    freq = str(line.get("frequency") or "one_off")
                    carried_line = {
                        **copy.deepcopy(line),
                        "id": new_id,
                        "status": "planned",
                        "cancel_reason": None,
                        "occurrences": engine.compute_occurrences(
                            line_id=new_id,
                            title=str(line.get("title") or ""),
                            year=yr,
                            frequency=freq,
                            occurrence_count=line.get("occurrence_count"),
                            due_days_after_period=line.get("due_days_after_period"),
                        ),
                        "created_at": _utcnow(),
                        "created_by": actor or "auditor",
                    }
                    plan_lines.append(carried_line)
                    changes.append(_make_change(
                        actor=actor,
                        source="carried_forward",
                        entity_type="plan_line",
                        entity_id=new_id,
                        field="carried_forward",
                        from_value=line.get("id"),
                        to_value=carried_line["title"],
                        reason=f"Carried recurring line forward from {src_yr}",
                    ))

            # Record completion outcomes from the source year into audit history.
            unit_ids_set = {str(u["id"]) for u in units}
            existing_keys = {(str(h["unit_id"]), int(h["year"])) for h in history}
            for outcome in completion_outcomes or []:
                if not isinstance(outcome, dict):
                    continue
                if outcome.get("completed") is False:
                    continue
                uid = str(outcome.get("unit_id") or "").strip()
                if not uid or uid not in unit_ids_set:
                    raise WorkspaceError(f"Completion outcome names unknown unit '{uid}'.")
                opinion = _canonical_opinion(pinned_meth, outcome.get("opinion"))
                eng_name = str(outcome.get("engagement") or "").strip()
                if (uid, src_yr) in existing_keys:
                    # Update existing entry for that year
                    for h in history:
                        if str(h["unit_id"]) == uid and int(h["year"]) == src_yr:
                            h["opinion"] = opinion
                            if eng_name:
                                h["engagement"] = eng_name
                            break
                else:
                    h_entry = {
                        "id": _new_id("hist"),
                        "unit_id": uid,
                        "year": src_yr,
                        "opinion": opinion,
                        "engagement": eng_name,
                    }
                    history.append(h_entry)
                    existing_keys.add((uid, src_yr))
                changes.append(_make_change(
                    actor=actor,
                    source="carried_forward",
                    entity_type="history",
                    entity_id=uid,
                    field=str(src_yr),
                    from_value=None,
                    to_value=opinion or "Completed",
                    reason=f"Recorded {src_yr} completion during carry-forward",
                ))

            for unit in units:
                changes.append(_make_change(
                    actor=actor,
                    source="carried_forward",
                    entity_type="unit",
                    entity_id=unit["id"],
                    field="carried_forward",
                    from_value=src_yr,
                    to_value=yr,
                    reason=f"Carried forward from {src_yr}",
                ))
        else:
            pinned_version = int(
                methodology_version
                if methodology_version is not None
                else latest_meth["version"]
            )
            meth_mod.load_methodology_version(workspace, pinned_version)

        record = {
            "year": yr,
            "as_of": str(as_of or "").strip(),
            "methodology_version": pinned_version,
            "carried_from_year": carried_from,
            "locked": False,
            "locked_at": None,
            "locked_by": None,
            "approved_plan_snapshot": None,
            "active_scenario_id": None,
            "units": units,
            "scores": scores,
            "history": history,
            "drivers": drivers,
            "plan_lines": plan_lines,
            "deferrals": [],
            "amendments": [],
            "created_at": _utcnow(),
            "updated_at": _utcnow(),
        }
        write_json_atomic(_assessment_path(workspace, yr), record)
        write_json_atomic(_changelog_path(workspace, yr), {"entries": changes})
        workspace.save()
    return get_assessment(workspace, yr)


# --------------------------------------------------------------- lock / unlock
def lock_assessment(workspace: Workspace, year: int, *, actor: str | None = None) -> dict:
    """Lock an approved assessment: freezes scores/ratings and snapshots the approved plan."""
    with meth_mod.plan_write(workspace):
        raw = _load_raw(workspace, year)
        if raw.get("locked"):
            return get_assessment(workspace, year)
        meth = _methodology_for(workspace, raw)
        computed = engine.compute_assessment(meth, raw)
        now = _utcnow()
        raw["locked"] = True
        raw["locked_at"] = now
        raw["locked_by"] = actor or "auditor"
        raw["approved_plan_snapshot"] = {
            "locked_at": now,
            "locked_by": actor or "auditor",
            "plan_lines": copy.deepcopy(computed["plan_lines"]),
            "deferrals": copy.deepcopy(computed["deferrals"]),
            "summary": copy.deepcopy(computed["summary"]),
        }
        raw["updated_at"] = now
        write_json_atomic(_assessment_path(workspace, year), raw)
        _append_changes(workspace, year, [
            _make_change(
                actor=actor,
                source="person",
                entity_type="assessment",
                entity_id=str(year),
                field="locked",
                from_value=False,
                to_value=True,
                reason="Assessment locked after Audit Committee approval",
            )
        ])
        workspace.save()
    return get_assessment(workspace, year)


def unlock_assessment(
    workspace: Workspace, year: int, *, reason: str, actor: str | None = None
) -> dict:
    """Unlock a locked assessment; unlocking is always a recorded act (section 7)."""
    clean_reason = str(reason or "").strip()
    if not clean_reason:
        raise WorkspaceError("A reason is required to unlock an approved assessment.")
    with meth_mod.plan_write(workspace):
        raw = _load_raw(workspace, year)
        if not raw.get("locked"):
            return get_assessment(workspace, year)
        raw["locked"] = False
        raw["updated_at"] = _utcnow()
        write_json_atomic(_assessment_path(workspace, year), raw)
        _append_changes(workspace, year, [
            _make_change(
                actor=actor,
                source="person",
                entity_type="assessment",
                entity_id=str(year),
                field="locked",
                from_value=True,
                to_value=False,
                reason=clean_reason,
            )
        ])
        workspace.save()
    return get_assessment(workspace, year)


# --------------------------------------------------------- methodology upgrade
def preview_methodology_upgrade(
    workspace: Workspace, year: int, *, target_version: int | None = None
) -> dict:
    """Recompute an assessment under a newer methodology version without saving."""
    raw = _load_raw(workspace, year)
    current_version = int(raw["methodology_version"])
    current_meth = meth_mod.load_methodology_version(workspace, current_version)
    latest = meth_mod.load_methodology(workspace)
    if target_version is None:
        if latest is None:
            raise WorkspaceError("No methodology found.")
        target_version = int(latest["version"])
    target_meth = meth_mod.load_methodology_version(workspace, int(target_version))

    before = engine.compute_assessment(current_meth, raw)
    after = engine.compute_assessment(target_meth, raw)
    before_by_id = {u["id"]: u for u in before["units"]}
    moved: list[dict] = []
    for after_u in after["units"]:
        before_u = before_by_id[after_u["id"]]
        if (
            before_u["score"] != after_u["score"]
            or before_u["computed_rating"] != after_u["computed_rating"]
            or before_u["final_rating"] != after_u["final_rating"]
            or before_u["due"] != after_u["due"]
            or before_u["coverage"] != after_u["coverage"]
        ):
            moved.append({
                "unit_id": after_u["id"],
                "name": after_u["name"],
                "before": {
                    "score": before_u["score"],
                    "computed_rating": before_u["computed_rating"],
                    "final_rating": before_u["final_rating"],
                    "due": before_u["due"],
                    "coverage": before_u["coverage"],
                },
                "after": {
                    "score": after_u["score"],
                    "computed_rating": after_u["computed_rating"],
                    "final_rating": after_u["final_rating"],
                    "due": after_u["due"],
                    "coverage": after_u["coverage"],
                },
            })
    return {
        "year": int(year),
        "from_version": current_version,
        "to_version": int(target_version),
        "problems": score_problems(target_meth, raw),
        "moved_count": len(moved),
        "moved_units": moved,
        "before_summary": before["summary"],
        "after_summary": after["summary"],
    }


def apply_methodology_upgrade(
    workspace: Workspace,
    year: int,
    *,
    target_version: int | None = None,
    reason: str = "",
    actor: str | None = None,
) -> dict:
    """Explicitly move an assessment onto a new methodology version (section 3.8)."""
    with meth_mod.plan_write(workspace):
        raw = _load_raw(workspace, year)
        _require_unlocked(raw, "upgrade methodology version")
        current_version = int(raw["methodology_version"])
        latest = meth_mod.load_methodology(workspace)
        if target_version is None:
            if latest is None:
                raise WorkspaceError("No methodology found.")
            target_version = int(latest["version"])
        target_meth = meth_mod.load_methodology_version(workspace, int(target_version))
        if int(target_version) == current_version:
            return get_assessment(workspace, year)
        _refuse_problems(
            score_problems(target_meth, raw),
            f"Cannot move {year} to methodology v{target_version}; fix these first",
        )
        raw["methodology_version"] = int(target_version)
        raw["active_scenario_id"] = None
        raw["updated_at"] = _utcnow()
        write_json_atomic(_assessment_path(workspace, year), raw)
        _append_changes(workspace, year, [
            _make_change(
                actor=actor,
                source="person",
                entity_type="assessment",
                entity_id=str(year),
                field="methodology_version",
                from_value=current_version,
                to_value=int(target_version),
                reason=reason or f"Upgraded assessment from methodology v{current_version} to v{target_version}",
            )
        ])
        workspace.save()
    return get_assessment(workspace, year)


# ------------------------------------------------------------------- units CRUD
def add_unit(
    workspace: Workspace,
    year: int,
    payload: dict,
    *,
    actor: str | None = None,
    source: str = "person",
) -> dict:
    with meth_mod.plan_write(workspace):
        raw = _load_raw(workspace, year)
        _require_unlocked(raw, "add a unit")
        name = str(payload.get("name") or "").strip()
        if not name:
            raise WorkspaceError("Unit name is required.")
        uid = str(payload.get("id") or "").strip() or _new_id("unit")
        if any(str(u["id"]) == uid for u in raw.get("units") or []):
            raise WorkspaceError(f"Unit id '{uid}' already exists in {year}.")
        unit = {
            "id": uid,
            "business_group": str(payload.get("business_group") or "").strip(),
            "name": name,
            "engagement": str(payload.get("engagement") or "").strip() or name,
            "description": str(payload.get("description") or "").strip(),
            "materiality_basis": str(payload.get("materiality_basis") or "").strip(),
            "in_scope": bool(payload.get("in_scope", True)),
        }
        raw.setdefault("units", []).append(unit)
        raw["updated_at"] = _utcnow()
        write_json_atomic(_assessment_path(workspace, year), raw)
        _append_changes(workspace, year, [
            _make_change(
                actor=actor,
                source=source,
                entity_type="unit",
                entity_id=uid,
                field="created",
                from_value=None,
                to_value=name,
                reason=str(payload.get("reason") or ""),
            )
        ])
        workspace.save()
    return get_assessment(workspace, year)


def update_unit(
    workspace: Workspace,
    year: int,
    unit_id: str,
    payload: dict,
    *,
    actor: str | None = None,
    source: str = "person",
) -> dict:
    with meth_mod.plan_write(workspace):
        raw = _load_raw(workspace, year)
        _require_unlocked(raw, "edit a unit")
        unit = next((u for u in raw.get("units") or [] if str(u["id"]) == str(unit_id)), None)
        if unit is None:
            raise WorkspaceError(f"Unit '{unit_id}' not found in {year}.")
        reason = str(payload.get("reason") or "").strip()
        changes: list[dict] = []
        for field in ("business_group", "name", "engagement", "description", "materiality_basis", "in_scope"):
            if field not in payload:
                continue
            new_val = bool(payload[field]) if field == "in_scope" else str(payload[field] or "").strip()
            if field == "name" and not new_val:
                raise WorkspaceError("Unit name cannot be empty.")
            if field == "engagement" and not new_val:
                new_val = unit["name"]
            old_val = unit.get(field)
            if old_val != new_val:
                unit[field] = new_val
                changes.append(_make_change(
                    actor=actor,
                    source=source,
                    entity_type="unit",
                    entity_id=unit_id,
                    field=field,
                    from_value=old_val,
                    to_value=new_val,
                    reason=reason,
                ))
        if changes:
            raw["updated_at"] = _utcnow()
            write_json_atomic(_assessment_path(workspace, year), raw)
            _append_changes(workspace, year, changes)
            workspace.save()
    return get_assessment(workspace, year)


def delete_unit(
    workspace: Workspace,
    year: int,
    unit_id: str,
    *,
    reason: str = "",
    actor: str | None = None,
) -> dict:
    with meth_mod.plan_write(workspace):
        raw = _load_raw(workspace, year)
        _require_unlocked(raw, "delete a unit")
        units = raw.get("units") or []
        target = next((u for u in units if str(u["id"]) == str(unit_id)), None)
        if target is None:
            raise WorkspaceError(f"Unit '{unit_id}' not found in {year}.")
        raw["units"] = [u for u in units if str(u["id"]) != str(unit_id)]
        (raw.get("scores") or {}).pop(str(unit_id), None)
        raw["history"] = [h for h in (raw.get("history") or []) if str(h.get("unit_id")) != str(unit_id)]
        raw["deferrals"] = [d for d in (raw.get("deferrals") or []) if str(d.get("unit_id")) != str(unit_id)]
        for line in raw.get("plan_lines") or []:
            if str(unit_id) in (line.get("unit_ids") or []):
                line["unit_ids"] = [u for u in line["unit_ids"] if str(u) != str(unit_id)]
        raw["updated_at"] = _utcnow()
        write_json_atomic(_assessment_path(workspace, year), raw)
        _append_changes(workspace, year, [
            _make_change(
                actor=actor,
                source="person",
                entity_type="unit",
                entity_id=unit_id,
                field="deleted",
                from_value=target.get("name"),
                to_value=None,
                reason=reason,
            )
        ])
        workspace.save()
    return get_assessment(workspace, year)


# -------------------------------------------------------------- score editing
def update_scores(
    workspace: Workspace,
    year: int,
    updates: list[dict],
    *,
    actor: str | None = None,
    source: str = "person",
) -> dict:
    """Batch-update factor scores, rationales, factor notes, and overrides.

    Each item in ``updates`` has ``unit_id`` plus any of ``factors``,
    ``factor_notes``, ``rationale``, ``override``, ``override_justification``,
    and ``reason``.
    """
    if not isinstance(updates, list) or not updates:
        raise WorkspaceError("At least one score update is required.")
    with meth_mod.plan_write(workspace):
        raw = _load_raw(workspace, year)
        _require_unlocked(raw, "edit scores or overrides")
        meth = _methodology_for(workspace, raw)
        factor_by_id = {f["id"]: f for f in meth.get("factors") or []}
        unit_ids = {str(u["id"]) for u in raw.get("units") or []}
        scores = raw.setdefault("scores", {})
        changes: list[dict] = []

        # Validate & stage edits before saving
        for edit in updates:
            if not isinstance(edit, dict):
                raise WorkspaceError("Each score update must be an object.")
            uid = str(edit.get("unit_id") or "").strip()
            if uid not in unit_ids:
                raise WorkspaceError(f"Unit '{uid}' not found in {year}.")
            reason = str(edit.get("reason") or "").strip()
            rec = scores.setdefault(uid, {
                "factors": {},
                "factor_notes": {},
                "rationale": "",
                "override": None,
                "override_justification": "",
            })
            rec.setdefault("factors", {})
            rec.setdefault("factor_notes", {})

            if "factors" in edit and isinstance(edit["factors"], dict):
                for fid, raw_val in edit["factors"].items():
                    if fid not in factor_by_id:
                        raise WorkspaceError(
                            f"Unknown factor '{fid}' for methodology v{meth['version']}."
                        )
                    fdef = factor_by_id[fid]
                    if raw_val is None or raw_val == "":
                        new_val = None
                    else:
                        try:
                            new_val = float(raw_val)
                        except (TypeError, ValueError) as error:
                            raise WorkspaceError(
                                f"Score for '{uid}.{fid}' must be numeric."
                            ) from error
                        if new_val < float(fdef["scale_min"]) or new_val > float(fdef["scale_max"]):
                            raise WorkspaceError(
                                f"Score {new_val} for '{uid}.{fid}' is outside "
                                f"[{fdef['scale_min']}, {fdef['scale_max']}]."
                            )
                        if int(new_val) == new_val:
                            new_val = int(new_val)
                    old_val = rec["factors"].get(fid)
                    if old_val != new_val:
                        if new_val is None:
                            rec["factors"].pop(fid, None)
                        else:
                            rec["factors"][fid] = new_val
                        changes.append(_make_change(
                            actor=actor,
                            source=source,
                            entity_type="score",
                            entity_id=uid,
                            field=f"factor.{fid}",
                            from_value=old_val,
                            to_value=new_val,
                            reason=reason,
                        ))

            if "factor_notes" in edit and isinstance(edit["factor_notes"], dict):
                for fid, note in edit["factor_notes"].items():
                    if fid not in factor_by_id:
                        raise WorkspaceError(f"Unknown factor '{fid}'.")
                    new_note = str(note or "").strip()
                    old_note = str(rec["factor_notes"].get(fid) or "")
                    if old_note != new_note:
                        if new_note:
                            rec["factor_notes"][fid] = new_note
                        else:
                            rec["factor_notes"].pop(fid, None)
                        changes.append(_make_change(
                            actor=actor,
                            source=source,
                            entity_type="score",
                            entity_id=uid,
                            field=f"factor_note.{fid}",
                            from_value=old_note or None,
                            to_value=new_note or None,
                            reason=reason,
                        ))

            if "rationale" in edit:
                new_rat = str(edit.get("rationale") or "").strip()
                old_rat = str(rec.get("rationale") or "")
                if old_rat != new_rat:
                    rec["rationale"] = new_rat
                    changes.append(_make_change(
                        actor=actor,
                        source=source,
                        entity_type="score",
                        entity_id=uid,
                        field="rationale",
                        from_value=old_rat or None,
                        to_value=new_rat or None,
                        reason=reason,
                    ))

            if "override" in edit or "override_justification" in edit:
                cand_ov = edit["override"] if "override" in edit else rec.get("override")
                cand_just = (
                    edit["override_justification"]
                    if "override_justification" in edit
                    else rec.get("override_justification")
                )
                # Compute this unit's rating from its (updated) factor scores to check up_only.
                unit_preview = engine.preview_unit(
                    meth,
                    factors=rec["factors"],
                    plan_year=int(raw["year"]),
                )
                valid_ov, valid_just = _validate_override(
                    meth,
                    unit_preview.get("computed_rating"),
                    cand_ov,
                    str(cand_just or ""),
                )
                old_ov = rec.get("override")
                old_just = str(rec.get("override_justification") or "")
                if old_ov != valid_ov:
                    rec["override"] = valid_ov
                    changes.append(_make_change(
                        actor=actor,
                        source=source,
                        entity_type="score",
                        entity_id=uid,
                        field="override",
                        from_value=old_ov,
                        to_value=valid_ov,
                        reason=valid_just or reason,
                    ))
                if old_just != valid_just:
                    rec["override_justification"] = valid_just
                    changes.append(_make_change(
                        actor=actor,
                        source=source,
                        entity_type="score",
                        entity_id=uid,
                        field="override_justification",
                        from_value=old_just or None,
                        to_value=valid_just or None,
                        reason=reason,
                    ))

        # A factor edit moves the computed rating under an override that was
        # valid when it was entered; recheck every edited unit, not only the
        # ones whose override was itself edited.
        edited = {str(edit.get("unit_id") or "").strip() for edit in updates}
        _refuse_problems(
            score_problems(meth, raw, unit_ids=edited),
            "These scores conflict with the methodology's override rules",
        )

        if changes:
            raw["updated_at"] = _utcnow()
            write_json_atomic(_assessment_path(workspace, year), raw)
            _append_changes(workspace, year, changes)
            workspace.save()
    return get_assessment(workspace, year)


# --------------------------------------------------------------- audit history
def add_history_entry(
    workspace: Workspace,
    year: int,
    payload: dict,
    *,
    actor: str | None = None,
    source: str = "person",
) -> dict:
    with meth_mod.plan_write(workspace):
        raw = _load_raw(workspace, year)
        _require_unlocked(raw, "edit audit history")
        meth = _methodology_for(workspace, raw)
        uid = str(payload.get("unit_id") or "").strip()
        if not any(str(u["id"]) == uid for u in raw.get("units") or []):
            raise WorkspaceError(f"Unit '{uid}' not found in {year}.")
        audit_year = _validate_year(payload.get("year"))
        opinion = _canonical_opinion(meth, payload.get("opinion"))
        engagement = str(payload.get("engagement") or "").strip()

        history = raw.setdefault("history", [])
        existing = next(
            (h for h in history if str(h.get("unit_id")) == uid and int(h.get("year")) == audit_year),
            None,
        )
        if existing is not None:
            old_val = existing.get("opinion")
            existing["opinion"] = opinion
            if engagement:
                existing["engagement"] = engagement
            change = _make_change(
                actor=actor,
                source=source,
                entity_type="history",
                entity_id=uid,
                field=str(audit_year),
                from_value=old_val,
                to_value=opinion or "Audited",
                reason=str(payload.get("reason") or ""),
            )
        else:
            entry = {
                "id": _new_id("hist"),
                "unit_id": uid,
                "year": audit_year,
                "opinion": opinion,
                "engagement": engagement,
            }
            history.append(entry)
            change = _make_change(
                actor=actor,
                source=source,
                entity_type="history",
                entity_id=uid,
                field=str(audit_year),
                from_value=None,
                to_value=opinion or "Audited",
                reason=str(payload.get("reason") or ""),
            )
        raw["updated_at"] = _utcnow()
        write_json_atomic(_assessment_path(workspace, year), raw)
        _append_changes(workspace, year, [change])
        workspace.save()
    return get_assessment(workspace, year)


def delete_history_entry(
    workspace: Workspace,
    year: int,
    entry_id: str,
    *,
    actor: str | None = None,
) -> dict:
    with meth_mod.plan_write(workspace):
        raw = _load_raw(workspace, year)
        _require_unlocked(raw, "edit audit history")
        history = raw.get("history") or []
        target = next((h for h in history if str(h.get("id")) == str(entry_id)), None)
        if target is None:
            raise WorkspaceError(f"Audit history entry '{entry_id}' not found.")
        raw["history"] = [h for h in history if str(h.get("id")) != str(entry_id)]
        raw["updated_at"] = _utcnow()
        write_json_atomic(_assessment_path(workspace, year), raw)
        _append_changes(workspace, year, [
            _make_change(
                actor=actor,
                source="person",
                entity_type="history",
                entity_id=str(target["unit_id"]),
                field=str(target["year"]),
                from_value=target.get("opinion") or "Audited",
                to_value=None,
                reason="Removed audit history entry",
            )
        ])
        workspace.save()
    return get_assessment(workspace, year)


# ----------------------------------------------- plan lines, deferrals, scenarios
def _validate_frequency(payload: dict) -> tuple[str, int | None, int | None]:
    freq = str(payload.get("frequency") or "one_off").strip().lower()
    if freq not in PLAN_FREQUENCIES:
        raise WorkspaceError(
            f"Invalid frequency '{freq}'. Expected one of: {', '.join(PLAN_FREQUENCIES)}."
        )
    occ_count: int | None = None
    if freq == "custom":
        try:
            occ_count = int(payload.get("occurrence_count"))
        except (TypeError, ValueError) as error:
            raise WorkspaceError("custom frequency requires integer occurrence_count >= 1.") from error
        if occ_count < 1:
            raise WorkspaceError("occurrence_count must be at least 1.")
    due_days: int | None = None
    if payload.get("due_days_after_period") not in (None, ""):
        try:
            due_days = int(payload["due_days_after_period"])
        except (TypeError, ValueError) as error:
            raise WorkspaceError("due_days_after_period must be an integer.") from error
        if due_days < 0:
            raise WorkspaceError("due_days_after_period cannot be negative.")
    return freq, occ_count, due_days


def add_plan_line(
    workspace: Workspace,
    year: int,
    payload: dict,
    *,
    actor: str | None = None,
    source: str = "person",
) -> dict:
    """Add a ``scoped_in`` or ``other`` plan line (allowed even after approval as an amendment)."""
    with meth_mod.plan_write(workspace):
        raw = _load_raw(workspace, year)
        meth = _methodology_for(workspace, raw)
        origin = str(payload.get("origin") or "other").strip().lower()
        if origin not in PLAN_LINE_ORIGINS:
            raise WorkspaceError(
                f"Manual plan line origin must be one of: {', '.join(PLAN_LINE_ORIGINS)}."
            )
        reason = str(payload.get("reason") or "").strip()
        if (origin == "scoped_in" or raw.get("locked")) and not reason:
            raise WorkspaceError(
                "A reason is required when scoping in a unit or amending an approved plan."
            )
        unit_by_id = {str(u["id"]): u for u in raw.get("units") or []}
        raw_uids = payload.get("unit_ids") or []
        if not isinstance(raw_uids, list):
            raise WorkspaceError("unit_ids must be a list.")
        unit_ids = [str(u).strip() for u in raw_uids if str(u).strip()]
        for uid in unit_ids:
            if uid not in unit_by_id:
                raise WorkspaceError(f"Plan line references unknown unit '{uid}'.")
        if origin == "scoped_in" and not unit_ids:
            raise WorkspaceError("A scoped_in plan line must name at least one unit.")

        title = str(payload.get("title") or "").strip()
        if not title:
            if unit_ids:
                first_u = unit_by_id[unit_ids[0]]
                title = str(first_u.get("engagement") or first_u.get("name"))
            else:
                raise WorkspaceError("Plan line title is required.")

        allowed_types = meth.get("plan_line_types") or []
        default_type = allowed_types[0] if allowed_types else "Risk-based"
        line_type = str(payload.get("type") or default_type).strip()
        if allowed_types and line_type not in allowed_types:
            raise WorkspaceError(
                f"Unknown plan line type '{line_type}'. Expected one of: {', '.join(allowed_types)}."
            )

        freq, occ_count, due_days = _validate_frequency(payload)
        entities = 1
        if payload.get("entities") not in (None, ""):
            try:
                entities = max(1, int(payload["entities"]))
            except (TypeError, ValueError) as error:
                raise WorkspaceError("entities must be a positive integer.") from error

        line_id = _new_id("pl")
        occurrences = engine.compute_occurrences(
            line_id=line_id,
            title=title,
            year=int(raw["year"]),
            frequency=freq,
            occurrence_count=occ_count,
            due_days_after_period=due_days,
        )
        line = {
            "id": line_id,
            "origin": origin,
            "title": title,
            "type": line_type,
            "unit_ids": unit_ids,
            "reason": reason,
            "frequency": freq,
            "occurrence_count": occ_count,
            "due_days_after_period": due_days,
            "occurrences": occurrences,
            "entities": len(occurrences) if freq != "one_off" else (len(unit_ids) or entities),
            "recurring": bool(payload.get("recurring", False)),
            "notes": str(payload.get("notes") or "").strip(),
            "status": "planned",
            "cancel_reason": None,
            "created_at": _utcnow(),
            "created_by": actor or "auditor",
        }
        raw.setdefault("plan_lines", []).append(line)
        _record_amendment(
            raw,
            actor=actor,
            action="add_line",
            target_id=line_id,
            target_title=title,
            reason=reason,
            detail={"origin": origin, "type": line_type, "unit_ids": unit_ids},
        )
        raw["updated_at"] = _utcnow()
        write_json_atomic(_assessment_path(workspace, year), raw)
        _append_changes(workspace, year, [
            _make_change(
                actor=actor,
                source=source,
                entity_type="plan_line",
                entity_id=line_id,
                field="added",
                from_value=None,
                to_value=title,
                reason=reason,
            )
        ])
        workspace.save()
    return get_assessment(workspace, year)


def update_plan_line(
    workspace: Workspace,
    year: int,
    line_id: str,
    payload: dict,
    *,
    actor: str | None = None,
) -> dict:
    """Update a manual plan line (title, clubbed units, type, frequency, notes, recurring)."""
    with meth_mod.plan_write(workspace):
        raw = _load_raw(workspace, year)
        meth = _methodology_for(workspace, raw)
        line = next((l for l in raw.get("plan_lines") or [] if str(l["id"]) == str(line_id)), None)
        if line is None:
            raise WorkspaceError(f"Plan line '{line_id}' not found.")
        reason = str(payload.get("reason") or "").strip()
        if raw.get("locked") and not reason:
            raise WorkspaceError("A reason is required to amend an approved plan.")

        unit_by_id = {str(u["id"]): u for u in raw.get("units") or []}
        changes: list[dict] = []

        if "title" in payload:
            new_title = str(payload.get("title") or "").strip()
            if not new_title:
                raise WorkspaceError("Plan line title cannot be empty.")
            if line["title"] != new_title:
                changes.append(_make_change(
                    actor=actor, source="person", entity_type="plan_line",
                    entity_id=line_id, field="title",
                    from_value=line["title"], to_value=new_title, reason=reason,
                ))
                line["title"] = new_title

        if "type" in payload:
            allowed_types = meth.get("plan_line_types") or []
            new_type = str(payload.get("type") or "").strip()
            if allowed_types and new_type not in allowed_types:
                raise WorkspaceError(f"Unknown plan line type '{new_type}'.")
            if line.get("type") != new_type:
                changes.append(_make_change(
                    actor=actor, source="person", entity_type="plan_line",
                    entity_id=line_id, field="type",
                    from_value=line.get("type"), to_value=new_type, reason=reason,
                ))
                line["type"] = new_type

        if "unit_ids" in payload:
            raw_uids = payload.get("unit_ids") or []
            if not isinstance(raw_uids, list):
                raise WorkspaceError("unit_ids must be a list.")
            new_uids = [str(u).strip() for u in raw_uids if str(u).strip()]
            for uid in new_uids:
                if uid not in unit_by_id:
                    raise WorkspaceError(f"Plan line references unknown unit '{uid}'.")
            if line.get("origin") == "scoped_in" and not new_uids:
                raise WorkspaceError("A scoped_in plan line must name at least one unit.")
            if line.get("unit_ids") != new_uids:
                changes.append(_make_change(
                    actor=actor, source="person", entity_type="plan_line",
                    entity_id=line_id, field="unit_ids",
                    from_value=line.get("unit_ids"), to_value=new_uids, reason=reason,
                ))
                line["unit_ids"] = new_uids

        if any(k in payload for k in ("frequency", "occurrence_count", "due_days_after_period")):
            merged_freq_payload = {
                "frequency": payload.get("frequency", line.get("frequency")),
                "occurrence_count": payload.get("occurrence_count", line.get("occurrence_count")),
                "due_days_after_period": payload.get("due_days_after_period", line.get("due_days_after_period")),
            }
            freq, occ_count, due_days = _validate_frequency(merged_freq_payload)
            line["frequency"] = freq
            line["occurrence_count"] = occ_count
            line["due_days_after_period"] = due_days
            line["occurrences"] = engine.compute_occurrences(
                line_id=line_id,
                title=line["title"],
                year=int(raw["year"]),
                frequency=freq,
                occurrence_count=occ_count,
                due_days_after_period=due_days,
                existing_occurrences=line.get("occurrences"),
            )
            changes.append(_make_change(
                actor=actor, source="person", entity_type="plan_line",
                entity_id=line_id, field="frequency",
                from_value=None, to_value=freq, reason=reason,
            ))

        if "recurring" in payload:
            line["recurring"] = bool(payload["recurring"])
        if "notes" in payload:
            line["notes"] = str(payload.get("notes") or "").strip()
        if "entities" in payload and payload["entities"] not in (None, ""):
            line["entities"] = max(1, int(payload["entities"]))

        if changes or any(k in payload for k in ("recurring", "notes", "entities")):
            _record_amendment(
                raw,
                actor=actor,
                action="update_line",
                target_id=line_id,
                target_title=line["title"],
                reason=reason,
            )
            raw["updated_at"] = _utcnow()
            write_json_atomic(_assessment_path(workspace, year), raw)
            _append_changes(workspace, year, changes)
            workspace.save()
    return get_assessment(workspace, year)


def cancel_plan_line(
    workspace: Workspace,
    year: int,
    line_id: str,
    *,
    reason: str,
    actor: str | None = None,
) -> dict:
    clean_reason = str(reason or "").strip()
    if not clean_reason:
        raise WorkspaceError("A reason is required to cancel a plan line.")
    with meth_mod.plan_write(workspace):
        raw = _load_raw(workspace, year)
        line = next((l for l in raw.get("plan_lines") or [] if str(l["id"]) == str(line_id)), None)
        if line is None:
            raise WorkspaceError(f"Plan line '{line_id}' not found.")
        line["status"] = "cancelled"
        line["cancel_reason"] = clean_reason
        _record_amendment(
            raw,
            actor=actor,
            action="cancel_line",
            target_id=line_id,
            target_title=line["title"],
            reason=clean_reason,
        )
        raw["updated_at"] = _utcnow()
        write_json_atomic(_assessment_path(workspace, year), raw)
        _append_changes(workspace, year, [
            _make_change(
                actor=actor,
                source="person",
                entity_type="plan_line",
                entity_id=line_id,
                field="status",
                from_value="planned",
                to_value="cancelled",
                reason=clean_reason,
            )
        ])
        workspace.save()
    return get_assessment(workspace, year)


def cancel_occurrence(
    workspace: Workspace,
    year: int,
    line_id: str,
    occurrence_id: str,
    *,
    reason: str,
    actor: str | None = None,
) -> dict:
    """Cancel one occurrence of a frequency-based plan line, leaving the rest intact."""
    clean_reason = str(reason or "").strip()
    if not clean_reason:
        raise WorkspaceError("A reason is required to cancel an occurrence.")
    with meth_mod.plan_write(workspace):
        raw = _load_raw(workspace, year)
        line = next((l for l in raw.get("plan_lines") or [] if str(l["id"]) == str(line_id)), None)
        if line is None:
            raise WorkspaceError(f"Plan line '{line_id}' not found.")
        occurrences = engine.compute_occurrences(
            line_id=line_id,
            title=str(line.get("title") or ""),
            year=int(raw["year"]),
            frequency=str(line.get("frequency") or "one_off"),
            occurrence_count=line.get("occurrence_count"),
            due_days_after_period=line.get("due_days_after_period"),
            existing_occurrences=line.get("occurrences"),
        )
        occ = next((o for o in occurrences if str(o["id"]) == str(occurrence_id)), None)
        if occ is None:
            raise WorkspaceError(f"Occurrence '{occurrence_id}' not found on line '{line_id}'.")
        occ["status"] = "cancelled"
        occ["cancel_reason"] = clean_reason
        occ["cancelled_by"] = actor or "auditor"
        occ["cancelled_at"] = _utcnow()
        line["occurrences"] = occurrences
        _record_amendment(
            raw,
            actor=actor,
            action="cancel_occurrence",
            target_id=occurrence_id,
            target_title=occ["label"],
            reason=clean_reason,
            detail={"line_id": line_id},
        )
        raw["updated_at"] = _utcnow()
        write_json_atomic(_assessment_path(workspace, year), raw)
        _append_changes(workspace, year, [
            _make_change(
                actor=actor,
                source="person",
                entity_type="plan_occurrence",
                entity_id=occurrence_id,
                field="status",
                from_value="planned",
                to_value="cancelled",
                reason=clean_reason,
            )
        ])
        workspace.save()
    return get_assessment(workspace, year)


def add_deferral(
    workspace: Workspace,
    year: int,
    payload: dict,
    *,
    actor: str | None = None,
    source: str = "person",
) -> dict:
    """Defer a due unit or due engagement out of the year, with a mandatory reason."""
    reason = str(payload.get("reason") or "").strip()
    if not reason:
        raise WorkspaceError("A reason is required to defer a due unit or engagement.")
    unit_id = str(payload.get("unit_id") or "").strip() or None
    engagement = str(payload.get("engagement") or "").strip() or None
    if not unit_id and not engagement:
        raise WorkspaceError("Specify unit_id or engagement to defer.")
    with meth_mod.plan_write(workspace):
        raw = _load_raw(workspace, year)
        meth = _methodology_for(workspace, raw)
        computed = engine.compute_assessment(meth, raw)
        matching = [
            u for u in computed["units"]
            if u["due"]
            and ((unit_id and u["id"] == unit_id) or (engagement and u["engagement"] == engagement))
        ]
        if not matching:
            target_label = unit_id or engagement
            raise WorkspaceError(f"No due unit matches '{target_label}' in {year}.")
        deferral_id = _new_id("def")
        target_title = matching[0]["name"] if unit_id else str(engagement)
        record = {
            "id": deferral_id,
            "unit_id": unit_id,
            "engagement": engagement,
            "reason": reason,
            "created_at": _utcnow(),
            "created_by": actor or "auditor",
        }
        raw.setdefault("deferrals", []).append(record)
        _record_amendment(
            raw,
            actor=actor,
            action="defer",
            target_id=deferral_id,
            target_title=target_title,
            reason=reason,
            detail={"unit_id": unit_id, "engagement": engagement},
        )
        raw["updated_at"] = _utcnow()
        write_json_atomic(_assessment_path(workspace, year), raw)
        _append_changes(workspace, year, [
            _make_change(
                actor=actor,
                source=source,
                entity_type="deferral",
                entity_id=unit_id or slugify(str(engagement)),
                field="deferred",
                from_value=False,
                to_value=True,
                reason=reason,
            )
        ])
        workspace.save()
    return get_assessment(workspace, year)


def remove_deferral(
    workspace: Workspace,
    year: int,
    deferral_id: str,
    *,
    reason: str = "",
    actor: str | None = None,
) -> dict:
    with meth_mod.plan_write(workspace):
        raw = _load_raw(workspace, year)
        deferrals = raw.get("deferrals") or []
        target = next((d for d in deferrals if str(d.get("id")) == str(deferral_id)), None)
        if target is None:
            raise WorkspaceError(f"Deferral '{deferral_id}' not found.")
        if raw.get("locked") and not str(reason or "").strip():
            raise WorkspaceError("A reason is required to remove a deferral on an approved plan.")
        raw["deferrals"] = [d for d in deferrals if str(d.get("id")) != str(deferral_id)]
        _record_amendment(
            raw,
            actor=actor,
            action="remove_deferral",
            target_id=deferral_id,
            target_title=str(target.get("engagement") or target.get("unit_id") or deferral_id),
            reason=reason or "Deferral removed",
        )
        raw["updated_at"] = _utcnow()
        write_json_atomic(_assessment_path(workspace, year), raw)
        _append_changes(workspace, year, [
            _make_change(
                actor=actor,
                source="person",
                entity_type="deferral",
                entity_id=str(target.get("unit_id") or target.get("engagement") or deferral_id),
                field="deferred",
                from_value=True,
                to_value=False,
                reason=reason or "Deferral removed",
            )
        ])
        workspace.save()
    return get_assessment(workspace, year)


def compare_assessment_scenarios(workspace: Workspace, year: int) -> list[dict]:
    raw = _load_raw(workspace, year)
    meth = _methodology_for(workspace, raw)
    return engine.compare_scenarios(meth, raw)


def activate_scenario(
    workspace: Workspace,
    year: int,
    scenario_id: str,
    *,
    actor: str | None = None,
) -> dict:
    """Set which named coverage scenario is active for this assessment year."""
    with meth_mod.plan_write(workspace):
        raw = _load_raw(workspace, year)
        _require_unlocked(raw, "switch coverage scenario")
        meth = _methodology_for(workspace, raw)
        old_sid = raw.get("active_scenario_id")
        if scenario_id in ("", engine.DEFAULT_SCENARIO_ID, None):
            # Stored explicitly: ``None`` would follow a scenario the
            # methodology marks active instead of the base cycles chosen here.
            new_sid = engine.DEFAULT_SCENARIO_ID
        else:
            known = {s["id"] for s in meth.get("coverage_scenarios") or []}
            if scenario_id not in known:
                raise WorkspaceError(f"Coverage scenario '{scenario_id}' not found in methodology.")
            new_sid = str(scenario_id)
        if old_sid != new_sid:
            raw["active_scenario_id"] = new_sid
            raw["updated_at"] = _utcnow()
            write_json_atomic(_assessment_path(workspace, year), raw)
            _append_changes(workspace, year, [
                _make_change(
                    actor=actor,
                    source="person",
                    entity_type="assessment",
                    entity_id=str(year),
                    field="active_scenario_id",
                    from_value=old_sid or "default",
                    to_value=new_sid or "default",
                    reason="Switched active coverage scenario",
                )
            ])
            workspace.save()
    return get_assessment(workspace, year)
