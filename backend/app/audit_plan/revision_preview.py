"""The exact before -> after reading of a ``risk.revision`` proposal (§5.2).

Computed through the real engine against the live assessment, so the auditor
reviews each unit's score, rating, due flag and coverage as they would stand if
the change were applied. Lives beside the store rather than in the worker
module: a worker transforms only its supplied bundle and never reads a
workspace.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping
from typing import Any

from ..workspaces import Workspace
from . import engine, store as plan_store


def _plain(value: object) -> object:
    if isinstance(value, Mapping):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    return value


def project_revision_proposal(
    workspace: Workspace,
    year: int,
    proposal: Mapping[str, Any],
    *,
    units_not_seen: list[dict] | None = None,
) -> dict[str, Any]:
    """Compute exact Polars before -> after projections for a revision proposal (§5.2).

    Returns enriched driver items and unit change items showing each unit's
    score, rating, due flag, coverage status before and after, and human-readable
    coverage movement (e.g. ``becomes due in 2026``).
    """
    proposal = _plain(proposal)
    assert isinstance(proposal, dict)
    # Every driver carries a ref from here on. The auditor accepts a subset,
    # and a ref derived later from a position in that subset would name
    # another driver than the one the unit changes point at.
    drivers = []
    for idx, drv in enumerate(proposal.get("drivers") or []):
        if isinstance(drv, dict):
            drv = dict(drv)
            drv["ref"] = str(drv.get("ref") or drv.get("id") or f"driver_{idx}")
            drivers.append(drv)
    raw_before = plan_store._load_raw(workspace, int(year))
    meth = plan_store._methodology_for(workspace, raw_before)
    before_comp = engine.compute_assessment(meth, raw_before)
    before_by_id = {u["id"]: u for u in before_comp["units"]}
    # Display names for the approval card, which has no methodology or universe
    # of its own to read ids against. The commit reads only the ids.
    factor_names = {str(f.get("id")): str(f.get("name") or f.get("id")) for f in meth.get("factors") or []}
    for drv in drivers:
        if isinstance(drv.get("impacted_units"), list):
            drv["impacted_units"] = [
                {**imp, "unit_name": (before_by_id.get(str(imp.get("unit_id"))) or {}).get("name")}
                if isinstance(imp, dict) else imp
                for imp in drv["impacted_units"]
            ]

    # Build a synthetic copy with all proposed unit changes applied to compute after state
    raw_after = copy.deepcopy(raw_before)
    scores_after = raw_after.setdefault("scores", {})
    for uc in proposal.get("unit_changes") or []:
        uid = str(uc.get("unit_id") or "")
        if uid not in before_by_id:
            continue
        rec = scores_after.setdefault(uid, {
            "factors": {},
            "factor_notes": {},
            "rationale": "",
            "override": None,
            "override_justification": "",
        })
        rec.setdefault("factors", {})
        for fc in uc.get("factor_changes") or []:
            rec["factors"][str(fc["factor"])] = fc["to"]
        if uc.get("rationale") is not None:
            rec["rationale"] = str(uc["rationale"])
        if uc.get("override") is not None:
            rec["override"] = str(uc["override"]).strip() or None
            rec["override_justification"] = str(uc.get("override_justification") or "")

    after_comp = engine.compute_assessment(meth, raw_after)
    after_by_id = {u["id"]: u for u in after_comp["units"]}

    projected_units: list[dict] = []
    for uc in proposal.get("unit_changes") or []:
        uid = str(uc.get("unit_id") or "")
        b = before_by_id.get(uid)
        a = after_by_id.get(uid)
        if b is None or a is None:
            continue
        movement: str | None = None
        if not b["due"] and a["due"]:
            movement = f"Becomes due in {year}"
        elif b["due"] and not a["due"]:
            movement = f"No longer due in {year}"
        elif b["coverage"] != a["coverage"]:
            movement = f"Coverage {b['coverage']} → {a['coverage']}"
        projected_units.append({
            "unit_id": uid,
            "name": b["name"],
            "business_group": b["business_group"],
            "engagement": b["engagement"],
            "driver_ref": uc.get("driver_ref"),
            "factor_changes": [
                {**fc, "factor_name": factor_names.get(str(fc.get("factor")), str(fc.get("factor")))}
                if isinstance(fc, dict) else fc
                for fc in uc.get("factor_changes") or []
            ],
            "rationale": uc.get("rationale"),
            "rationale_before": b["rationale"],
            "override": uc.get("override"),
            "override_justification": uc.get("override_justification") or "",
            "before": {
                "group_totals": b["group_totals"],
                "score": b["score"],
                "computed_rating": b["computed_rating"],
                "final_rating": b["final_rating"],
                "due": b["due"],
                "coverage": b["coverage"],
            },
            "after": {
                "group_totals": a["group_totals"],
                "score": a["score"],
                "computed_rating": a["computed_rating"],
                "final_rating": a["final_rating"],
                "due": a["due"],
                "coverage": a["coverage"],
            },
            "coverage_movement": movement,
        })

    return {
        "summary": str(proposal.get("summary") or ""),
        "drivers": drivers,
        "unit_changes": projected_units,
        "units_not_seen": list(units_not_seen or []),
        "before_summary": before_comp["summary"],
        "after_summary": after_comp["summary"],
    }
