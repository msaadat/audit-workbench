"""Data-driven risk assessment methodology: schema, validation, effective weights,
and immutable versioned storage.

A methodology is pure data stored under ``Plan/methodology.json`` (current) and
``Plan/methodology_versions/v<n>.json`` (immutable history). Saving a modified
methodology creates a new version without silently altering any existing
assessment.
"""

from __future__ import annotations

import copy
import json
import re
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..workspaces import Workspace, WorkspaceError, workspace_write_lock, write_json_atomic
from . import formula

PLAN_DIRNAME = "Plan"
METHODOLOGY_FILENAME = "methodology.json"
VERSIONS_DIRNAME = "methodology_versions"

AGGREGATIONS = ("sum", "mean", "max", "weighted_sum", "weighted_mean")
RATING_RULES = ("bands", "matrix")
OVERRIDE_DIRECTIONS = ("any", "up_only")
NEVER_AUDITED_MODES = ("due", "not_due")
ENGAGEMENT_RATINGS = ("highest",)
ENGAGEMENT_DUE_MODES = ("any_unit_due", "all_units_due")

DEFAULT_OPINIONS = ["Satisfactory", "Fair", "Marginal", "Unsatisfactory"]

#: The opinion of an engagement that issues none (a regulatory certification, a
#: special review). Always accepted beside a methodology's own scale and never
#: part of it: the scale is ordered best first, and "not rated" is neither.
NOT_RATED = "N/A"
_NOT_RATED_SPELLINGS = frozenset({"n/a", "na", "not rated", "not applicable", "unrated"})


def is_not_rated(value: object) -> bool:
    return str(value or "").strip().casefold() in _NOT_RATED_SPELLINGS


def canonical_opinion(opinions: list[str], value: object) -> str | None:
    """``value`` as the methodology spells it: "" when blank, ``NOT_RATED`` for
    an unrated engagement, None when it is not on the scale. With no scale
    declared any stated opinion stands."""
    text = str(value or "").strip()
    if not text:
        return ""
    if is_not_rated(text):
        return NOT_RATED
    if not opinions:
        return text
    return next((op for op in opinions if op.casefold() == text.casefold()), None)
DEFAULT_PLAN_LINE_TYPES = [
    "Risk-based",
    "Regulatory",
    "Special",
    "Ad hoc",
    "Management request",
]

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_FACTOR_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _as_number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _as_int(value: Any) -> int | None:
    num = _as_number(value)
    if num is None or int(num) != num:
        return None
    return int(num)


def _as_bool(value: Any, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in {"true", "yes", "1", "on"}:
        return True
    if text in {"false", "no", "0", "off"}:
        return False
    return default


@contextmanager
def plan_write(workspace: Workspace):
    """Hold the workspace writer lock and refuse a stale writer up front.

    Plan files are written before ``workspace.save()`` advances the revision,
    so the revision is checked here, before anything is written: a request
    answered with a conflict must have changed nothing.
    """
    with workspace_write_lock(workspace.root):
        workspace.assert_current()
        yield


def _plan_root(workspace: Workspace) -> Path:
    return workspace.root / PLAN_DIRNAME


def _methodology_path(workspace: Workspace) -> Path:
    return _plan_root(workspace) / METHODOLOGY_FILENAME


def _versions_dir(workspace: Workspace) -> Path:
    return _plan_root(workspace) / VERSIONS_DIRNAME


def _version_path(workspace: Workspace, version: int) -> Path:
    return _versions_dir(workspace) / f"v{int(version)}.json"


def _strip_meta(definition: dict) -> dict:
    """Material content of a methodology, excluding version stamp and timestamp."""
    return {
        key: value
        for key, value in definition.items()
        if key not in ("version", "updated_at", "updated_by")
    }


def validate_methodology(payload: dict) -> tuple[dict, list[dict]]:
    """Validate and normalize a methodology definition.

    Returns ``(normalized, errors)``. Every error carries ``field`` and
    ``message`` so both API responses and Excel import diagnostics can present
    pinpointed issues.
    """
    errors: list[dict] = []
    if not isinstance(payload, dict):
        return {}, [{"field": "methodology", "message": "Methodology must be an object."}]

    name = str(payload.get("name") or "").strip()
    if not name:
        errors.append({"field": "name", "message": "Methodology name is required."})

    # 1. Factor groups
    raw_groups = payload.get("groups")
    groups: list[dict] = []
    group_ids: list[str] = []
    group_by_id: dict[str, dict] = {}
    if not isinstance(raw_groups, list) or not raw_groups:
        errors.append({"field": "groups", "message": "At least one factor group is required."})
    else:
        for idx, raw in enumerate(raw_groups):
            prefix = f"groups[{idx}]"
            if not isinstance(raw, dict):
                errors.append({"field": prefix, "message": "Factor group must be an object."})
                continue
            gid = str(raw.get("id") or "").strip()
            gname = str(raw.get("name") or "").strip() or gid
            agg = str(raw.get("aggregation") or "sum").strip().lower()
            if not gid or not _IDENT_RE.fullmatch(gid):
                errors.append({
                    "field": f"{prefix}.id",
                    "message": (
                        f"Group id '{gid}' must start with a letter or underscore and "
                        "contain only letters, digits, and underscores."
                    ),
                })
                continue
            if gid in formula.ALLOWED_FUNCTIONS:
                errors.append({
                    "field": f"{prefix}.id",
                    "message": f"Group id '{gid}' conflicts with a reserved formula function.",
                })
                continue
            if gid in group_by_id:
                errors.append({
                    "field": f"{prefix}.id",
                    "message": f"Duplicate factor group id '{gid}'.",
                })
                continue
            if agg not in AGGREGATIONS:
                errors.append({
                    "field": f"{prefix}.aggregation",
                    "message": (
                        f"Invalid aggregation '{agg}' for group '{gid}'. "
                        f"Expected one of: {', '.join(AGGREGATIONS)}."
                    ),
                })
            entry = {"id": gid, "name": gname, "aggregation": agg}
            groups.append(entry)
            group_ids.append(gid)
            group_by_id[gid] = entry

    # 2. Factors
    raw_factors = payload.get("factors")
    factors: list[dict] = []
    seen_factors: set[str] = set()
    factors_per_group: dict[str, list[dict]] = {gid: [] for gid in group_ids}
    if not isinstance(raw_factors, list) or not raw_factors:
        errors.append({"field": "factors", "message": "At least one factor is required."})
    else:
        for idx, raw in enumerate(raw_factors):
            prefix = f"factors[{idx}]"
            if not isinstance(raw, dict):
                errors.append({"field": prefix, "message": "Factor must be an object."})
                continue
            fid = str(raw.get("id") or "").strip()
            gid = str(raw.get("group") or "").strip()
            fname = str(raw.get("name") or "").strip() or fid
            smin = _as_number(raw.get("scale_min"))
            smax = _as_number(raw.get("scale_max"))
            weight = _as_number(raw.get("weight"))
            guidance = str(raw.get("guidance") or "").strip()

            if not fid or not _FACTOR_ID_RE.fullmatch(fid):
                errors.append({
                    "field": f"{prefix}.id",
                    "message": f"Invalid factor id '{fid}'.",
                })
                continue
            if fid in seen_factors:
                errors.append({
                    "field": f"{prefix}.id",
                    "message": f"Duplicate factor id '{fid}'.",
                })
                continue
            seen_factors.add(fid)

            if gid not in group_by_id:
                errors.append({
                    "field": f"{prefix}.group",
                    "message": f"Factor '{fid}' references unknown group '{gid}'.",
                })
            if smin is None or smax is None:
                errors.append({
                    "field": f"{prefix}.scale",
                    "message": f"Factor '{fid}' must specify numeric scale_min and scale_max.",
                })
            elif smin >= smax:
                errors.append({
                    "field": f"{prefix}.scale",
                    "message": f"Factor '{fid}' scale_min ({smin}) must be less than scale_max ({smax}).",
                })
            if gid in group_by_id and group_by_id[gid]["aggregation"] in ("weighted_sum", "weighted_mean"):
                if weight is None or weight <= 0:
                    errors.append({
                        "field": f"{prefix}.weight",
                        "message": (
                            f"Factor '{fid}' requires a positive weight because group "
                            f"'{gid}' uses '{group_by_id[gid]['aggregation']}'."
                        ),
                    })
            elif weight is not None and weight < 0:
                errors.append({
                    "field": f"{prefix}.weight",
                    "message": f"Factor '{fid}' weight cannot be negative.",
                })

            entry = {
                "id": fid,
                "group": gid,
                "name": fname,
                "scale_min": smin if smin is not None else 1.0,
                "scale_max": smax if smax is not None else 10.0,
                "weight": weight,
                "guidance": guidance,
            }
            factors.append(entry)
            if gid in factors_per_group:
                factors_per_group[gid].append(entry)

    for gid in group_ids:
        if not factors_per_group.get(gid):
            errors.append({
                "field": "factors",
                "message": f"Factor group '{gid}' has no factors.",
            })

    # 3. Rating rule & score formula
    rating_rule = str(payload.get("rating_rule") or "bands").strip().lower()
    if rating_rule not in RATING_RULES:
        errors.append({
            "field": "rating_rule",
            "message": f"rating_rule must be one of: {', '.join(RATING_RULES)}.",
        })

    score_formula = str(payload.get("score_formula") or "").strip()
    if rating_rule == "bands" and not score_formula:
        errors.append({
            "field": "score_formula",
            "message": "score_formula is required when rating_rule is 'bands'.",
        })
    elif score_formula and group_ids:
        try:
            formula.parse_formula(score_formula, group_ids)
        except formula.FormulaError as error:
            errors.append({"field": "score_formula", "message": str(error)})

    # 4. Ratings scale (ordered highest risk first)
    raw_ratings = payload.get("ratings")
    ratings: list[dict] = []
    rating_ids: set[str] = set()
    if not isinstance(raw_ratings, list) or not raw_ratings:
        errors.append({"field": "ratings", "message": "At least one rating level is required."})
    else:
        prev_min: float | None = None
        for idx, raw in enumerate(raw_ratings):
            prefix = f"ratings[{idx}]"
            if not isinstance(raw, dict):
                errors.append({"field": prefix, "message": "Rating must be an object."})
                continue
            rid = str(raw.get("id") or "").strip()
            rlabel = str(raw.get("label") or "").strip() or rid
            min_score = _as_number(raw.get("min_score"))
            cycle_years = _as_int(raw.get("cycle_years"))
            colour = str(raw.get("colour") or raw.get("color") or "").strip()

            if not rid:
                errors.append({"field": f"{prefix}.id", "message": "Rating id is required."})
                continue
            if rid in rating_ids:
                errors.append({"field": f"{prefix}.id", "message": f"Duplicate rating id '{rid}'."})
                continue
            rating_ids.add(rid)

            if cycle_years is None or cycle_years < 1:
                errors.append({
                    "field": f"{prefix}.cycle_years",
                    "message": f"Rating '{rid}' cycle_years must be a positive integer.",
                })
            if rating_rule == "bands":
                if min_score is None:
                    errors.append({
                        "field": f"{prefix}.min_score",
                        "message": f"Rating '{rid}' requires numeric min_score under 'bands' rule.",
                    })
                elif prev_min is not None and min_score >= prev_min:
                    errors.append({
                        "field": f"{prefix}.min_score",
                        "message": (
                            f"Rating '{rid}' min_score ({min_score}) must be strictly less "
                            f"than the higher rating's min_score ({prev_min})."
                        ),
                    })
                if min_score is not None:
                    prev_min = min_score

            ratings.append({
                "id": rid,
                "label": rlabel,
                "min_score": min_score if rating_rule == "bands" else None,
                "cycle_years": cycle_years if cycle_years is not None else 1,
                "colour": colour,
            })

    # 5. Matrix rule (optional alternative to bands)
    matrix_row_group: str | None = None
    matrix_column_group: str | None = None
    matrix_bands: dict[str, list[dict]] | None = None
    rating_matrix: list[dict] | None = None
    if rating_rule == "matrix":
        matrix_row_group = str(payload.get("matrix_row_group") or "").strip()
        matrix_column_group = str(payload.get("matrix_column_group") or "").strip()
        if matrix_row_group not in group_by_id:
            errors.append({
                "field": "matrix_row_group",
                "message": f"matrix_row_group '{matrix_row_group}' must name a declared factor group.",
            })
        if matrix_column_group not in group_by_id:
            errors.append({
                "field": "matrix_column_group",
                "message": f"matrix_column_group '{matrix_column_group}' must name a declared factor group.",
            })
        if matrix_row_group and matrix_row_group == matrix_column_group:
            errors.append({
                "field": "matrix_column_group",
                "message": "matrix_row_group and matrix_column_group must be distinct groups.",
            })

        raw_bands = payload.get("matrix_bands")
        matrix_bands = {"row": [], "column": []}
        if not isinstance(raw_bands, dict):
            errors.append({
                "field": "matrix_bands",
                "message": "matrix_bands must declare 'row' and 'column' band lists.",
            })
        else:
            for axis in ("row", "column"):
                axis_raw = raw_bands.get(axis)
                if not isinstance(axis_raw, list) or not axis_raw:
                    errors.append({
                        "field": f"matrix_bands.{axis}",
                        "message": f"matrix_bands.{axis} requires at least one band.",
                    })
                    continue
                seen_bands: set[str] = set()
                prev_band_min: float | None = None
                for b_idx, band_obj in enumerate(axis_raw):
                    b_prefix = f"matrix_bands.{axis}[{b_idx}]"
                    if not isinstance(band_obj, dict):
                        errors.append({"field": b_prefix, "message": "Band must be an object."})
                        continue
                    b_label = str(band_obj.get("band") or "").strip()
                    b_min = _as_number(band_obj.get("min_score"))
                    if not b_label:
                        errors.append({"field": f"{b_prefix}.band", "message": "Band label is required."})
                        continue
                    if b_label in seen_bands:
                        errors.append({
                            "field": f"{b_prefix}.band",
                            "message": f"Duplicate {axis} band '{b_label}'.",
                        })
                        continue
                    seen_bands.add(b_label)
                    if b_min is None:
                        errors.append({
                            "field": f"{b_prefix}.min_score",
                            "message": f"Band '{b_label}' requires numeric min_score.",
                        })
                    elif prev_band_min is not None and b_min >= prev_band_min:
                        errors.append({
                            "field": f"{b_prefix}.min_score",
                            "message": (
                                f"Band '{b_label}' min_score ({b_min}) must be strictly less "
                                f"than the higher band's min_score ({prev_band_min})."
                            ),
                        })
                    if b_min is not None:
                        prev_band_min = b_min
                    matrix_bands[axis].append({"band": b_label, "min_score": b_min if b_min is not None else 0.0})

        raw_matrix = payload.get("rating_matrix")
        rating_matrix = []
        row_band_names = [b["band"] for b in matrix_bands["row"]]
        col_band_names = [b["band"] for b in matrix_bands["column"]]
        seen_cells: set[tuple[str, str]] = set()
        if not isinstance(raw_matrix, list) or not raw_matrix:
            errors.append({
                "field": "rating_matrix",
                "message": "rating_matrix must define a rating for each (row_band, column_band) pair.",
            })
        else:
            for c_idx, cell in enumerate(raw_matrix):
                c_prefix = f"rating_matrix[{c_idx}]"
                if not isinstance(cell, dict):
                    errors.append({"field": c_prefix, "message": "Matrix cell must be an object."})
                    continue
                rb = str(cell.get("row_band") or "").strip()
                cb = str(cell.get("column_band") or "").strip()
                rt = str(cell.get("rating") or "").strip()
                if rb not in row_band_names:
                    errors.append({
                        "field": f"{c_prefix}.row_band",
                        "message": f"Unknown row_band '{rb}'.",
                    })
                if cb not in col_band_names:
                    errors.append({
                        "field": f"{c_prefix}.column_band",
                        "message": f"Unknown column_band '{cb}'.",
                    })
                if rt not in rating_ids:
                    errors.append({
                        "field": f"{c_prefix}.rating",
                        "message": f"Matrix cell ({rb}, {cb}) references unknown rating '{rt}'.",
                    })
                pair = (rb, cb)
                if pair in seen_cells:
                    errors.append({
                        "field": c_prefix,
                        "message": f"Duplicate rating_matrix cell ({rb}, {cb}).",
                    })
                seen_cells.add(pair)
                rating_matrix.append({"row_band": rb, "column_band": cb, "rating": rt})

            expected_cells = {(rb, cb) for rb in row_band_names for cb in col_band_names}
            missing = sorted(expected_cells - seen_cells)
            if missing:
                missing_str = ", ".join(f"({r}, {c})" for r, c in missing[:5])
                errors.append({
                    "field": "rating_matrix",
                    "message": f"rating_matrix is missing cells: {missing_str}.",
                })

    # 6. Overrides
    raw_override = payload.get("override") if isinstance(payload.get("override"), dict) else {}
    override_direction = str(raw_override.get("direction") or "any").strip().lower()
    if override_direction not in OVERRIDE_DIRECTIONS:
        errors.append({
            "field": "override.direction",
            "message": f"override.direction must be one of: {', '.join(OVERRIDE_DIRECTIONS)}.",
        })
    override = {
        "allowed": _as_bool(raw_override.get("allowed"), True),
        "justification_required": _as_bool(raw_override.get("justification_required"), True),
        "direction": override_direction if override_direction in OVERRIDE_DIRECTIONS else "any",
    }

    # 7. Coverage policy
    raw_cov = payload.get("coverage") if isinstance(payload.get("coverage"), dict) else {}
    never_audited = str(raw_cov.get("never_audited") or "due").strip().lower()
    if never_audited not in NEVER_AUDITED_MODES:
        errors.append({
            "field": "coverage.never_audited",
            "message": f"coverage.never_audited must be one of: {', '.join(NEVER_AUDITED_MODES)}.",
        })
    engagement_rating = str(raw_cov.get("engagement_rating") or "highest").strip().lower()
    if engagement_rating not in ENGAGEMENT_RATINGS:
        errors.append({
            "field": "coverage.engagement_rating",
            "message": f"coverage.engagement_rating must be one of: {', '.join(ENGAGEMENT_RATINGS)}.",
        })
    engagement_due = str(raw_cov.get("engagement_due") or "any_unit_due").strip().lower()
    if engagement_due not in ENGAGEMENT_DUE_MODES:
        errors.append({
            "field": "coverage.engagement_due",
            "message": f"coverage.engagement_due must be one of: {', '.join(ENGAGEMENT_DUE_MODES)}.",
        })
    coverage = {
        "never_audited": never_audited if never_audited in NEVER_AUDITED_MODES else "due",
        "engagement_rating": engagement_rating if engagement_rating in ENGAGEMENT_RATINGS else "highest",
        "engagement_due": engagement_due if engagement_due in ENGAGEMENT_DUE_MODES else "any_unit_due",
    }

    # 8. Opinions & plan line types
    raw_opinions = payload.get("opinions")
    if raw_opinions is None:
        opinions = list(DEFAULT_OPINIONS)
    elif isinstance(raw_opinions, list):
        opinions = [str(item).strip() for item in raw_opinions if str(item).strip()]
    else:
        errors.append({"field": "opinions", "message": "opinions must be a list of strings."})
        opinions = list(DEFAULT_OPINIONS)
    for op in opinions:
        if is_not_rated(op):
            errors.append({
                "field": "opinions",
                "message": f"'{op}' is reserved: {NOT_RATED} (not rated) is always accepted "
                           "and is not part of the ordered opinion scale.",
            })

    raw_types = payload.get("plan_line_types")
    if raw_types is None:
        plan_line_types = list(DEFAULT_PLAN_LINE_TYPES)
    elif isinstance(raw_types, list):
        plan_line_types = [str(item).strip() for item in raw_types if str(item).strip()]
    else:
        errors.append({"field": "plan_line_types", "message": "plan_line_types must be a list of strings."})
        plan_line_types = list(DEFAULT_PLAN_LINE_TYPES)

    # 9. Named coverage scenarios (Phase 2)
    raw_scenarios = payload.get("coverage_scenarios") or []
    coverage_scenarios: list[dict] = []
    if not isinstance(raw_scenarios, list):
        errors.append({"field": "coverage_scenarios", "message": "coverage_scenarios must be a list."})
    else:
        seen_scenarios: set[str] = set()
        active_count = 0
        for s_idx, raw_s in enumerate(raw_scenarios):
            s_prefix = f"coverage_scenarios[{s_idx}]"
            if not isinstance(raw_s, dict):
                errors.append({"field": s_prefix, "message": "Coverage scenario must be an object."})
                continue
            sid = str(raw_s.get("id") or "").strip()
            sname = str(raw_s.get("name") or "").strip() or sid
            cycles_raw = raw_s.get("cycle_years")
            is_active = _as_bool(raw_s.get("active"), False)
            if not sid:
                errors.append({"field": f"{s_prefix}.id", "message": "Scenario id is required."})
                continue
            if sid == "default":
                errors.append({
                    "field": f"{s_prefix}.id",
                    "message": "Scenario id 'default' is reserved for the rating scale's own cycles.",
                })
                continue
            if sid in seen_scenarios:
                errors.append({"field": f"{s_prefix}.id", "message": f"Duplicate scenario id '{sid}'."})
                continue
            seen_scenarios.add(sid)
            if is_active:
                active_count += 1
            parsed_cycles: dict[str, int] = {}
            if not isinstance(cycles_raw, dict):
                errors.append({
                    "field": f"{s_prefix}.cycle_years",
                    "message": f"Scenario '{sid}' cycle_years must map each rating id to a positive integer.",
                })
            else:
                for rid in rating_ids:
                    cy = _as_int(cycles_raw.get(rid))
                    if cy is None or cy < 1:
                        errors.append({
                            "field": f"{s_prefix}.cycle_years.{rid}",
                            "message": f"Scenario '{sid}' requires a positive integer cycle_years for rating '{rid}'.",
                        })
                    else:
                        parsed_cycles[rid] = cy
                unknown_rids = sorted(set(cycles_raw) - rating_ids)
                if unknown_rids:
                    errors.append({
                        "field": f"{s_prefix}.cycle_years",
                        "message": f"Scenario '{sid}' names unknown ratings: {', '.join(unknown_rids)}.",
                    })
            coverage_scenarios.append({
                "id": sid,
                "name": sname,
                "cycle_years": parsed_cycles,
                "active": is_active,
            })
        if active_count > 1:
            errors.append({
                "field": "coverage_scenarios",
                "message": "At most one coverage scenario may be marked active.",
            })

    normalized = {
        "name": name,
        "groups": groups,
        "factors": factors,
        "score_formula": score_formula,
        "rating_rule": rating_rule,
        "ratings": ratings,
        **(
            {
                "matrix_row_group": matrix_row_group,
                "matrix_column_group": matrix_column_group,
                "matrix_bands": matrix_bands,
                "rating_matrix": rating_matrix,
            }
            if rating_rule == "matrix"
            else {}
        ),
        "override": override,
        "coverage": coverage,
        "opinions": opinions,
        "plan_line_types": plan_line_types,
        "coverage_scenarios": coverage_scenarios,
    }
    return normalized, errors


def require_valid_methodology(payload: dict) -> dict:
    normalized, errors = validate_methodology(payload)
    if errors:
        detail = "; ".join(f"{e['field']}: {e['message']}" for e in errors[:5])
        if len(errors) > 5:
            detail += f" (+{len(errors) - 5} more)"
        raise WorkspaceError(f"Invalid methodology: {detail}")
    return normalized


def _group_bounds(group: dict, group_factors: list[dict]) -> tuple[float, float]:
    """Minimum and maximum possible aggregated values for one factor group."""
    agg = group["aggregation"]
    mins = [float(f["scale_min"]) for f in group_factors]
    maxs = [float(f["scale_max"]) for f in group_factors]
    if agg == "sum":
        return sum(mins), sum(maxs)
    if agg == "mean":
        return sum(mins) / len(mins), sum(maxs) / len(maxs)
    if agg == "max":
        return max(mins), max(maxs)
    if agg == "weighted_sum":
        weights = [float(f["weight"]) for f in group_factors]
        return (
            sum(m * w for m, w in zip(mins, weights)),
            sum(m * w for m, w in zip(maxs, weights)),
        )
    if agg == "weighted_mean":
        weights = [float(f["weight"]) for f in group_factors]
        total_w = sum(weights)
        return (
            sum(m * w for m, w in zip(mins, weights)) / total_w,
            sum(m * w for m, w in zip(maxs, weights)) / total_w,
        )
    return 0.0, 0.0


def effective_weights(methodology: dict) -> list[dict]:
    """Compute each group's min/max possible total and effective contribution
    under ``score_formula`` (section 3.7).

    For the §3.7 worked example (10 IR factors on 1–10 with ``IR * 0.8``,
    2 CR factors on 1–10 with ``CR * 0.2``), IR can contribute up to 80 points
    (95.24% of max score) and CR up to 4 points (4.76%).
    """
    factors_by_group: dict[str, list[dict]] = {g["id"]: [] for g in methodology.get("groups") or []}
    for factor in methodology.get("factors") or []:
        factors_by_group.setdefault(factor["group"], []).append(factor)

    expr = str(methodology.get("score_formula") or "").strip()
    bounds = {
        g["id"]: _group_bounds(g, factors_by_group.get(g["id"]) or [])
        for g in methodology.get("groups") or []
    }

    zero_env = {gid: 0.0 for gid in bounds}
    min_env = {gid: bounds[gid][0] for gid in bounds}
    rows: list[dict] = []
    contributions: dict[str, float | None] = {}
    for g in methodology.get("groups") or []:
        gid = g["id"]
        gmin, gmax = bounds[gid]
        max_contrib: float | None = None
        span_contrib: float | None = None
        if expr:
            try:
                base_zero = formula.evaluate_scalar(expr, zero_env) or 0.0
                only_max = formula.evaluate_scalar(expr, {**zero_env, gid: gmax})
                if only_max is not None:
                    max_contrib = round(only_max - base_zero, 4)
                base_min = formula.evaluate_scalar(expr, min_env)
                raised = formula.evaluate_scalar(expr, {**min_env, gid: gmax})
                if base_min is not None and raised is not None:
                    span_contrib = round(raised - base_min, 4)
            except formula.FormulaError:
                max_contrib = None
                span_contrib = None
        contributions[gid] = max_contrib
        rows.append({
            "group_id": gid,
            "name": g["name"],
            "aggregation": g["aggregation"],
            "factor_count": len(factors_by_group.get(gid) or []),
            "min_group_value": round(gmin, 4),
            "max_group_value": round(gmax, 4),
            "max_contribution": max_contrib,
            "span_contribution": span_contrib,
            "effective_share": None,
        })

    positive_total = sum(v for v in contributions.values() if v is not None and v > 0)
    if positive_total > 0:
        for row in rows:
            val = row["max_contribution"]
            if val is not None and val >= 0:
                row["effective_share"] = round(val / positive_total, 4)
    return rows


# ------------------------------------------------------------------ storage
def load_methodology(workspace: Workspace) -> dict | None:
    """Load the workspace's active methodology, or ``None`` if not configured yet."""
    path = _methodology_path(workspace)
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise WorkspaceError(f"Methodology file is unreadable: {error}") from error


def load_methodology_version(workspace: Workspace, version: int) -> dict:
    """Load an immutable saved methodology version."""
    path = _version_path(workspace, version)
    if not path.is_file():
        raise WorkspaceError(f"Methodology version {version} not found.")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise WorkspaceError(f"Methodology version {version} is unreadable: {error}") from error


def list_methodology_versions(workspace: Workspace) -> list[dict]:
    """List saved methodology versions, newest first."""
    folder = _versions_dir(workspace)
    if not folder.is_dir():
        return []
    items: list[dict] = []
    for path in sorted(folder.glob("v*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        items.append({
            "version": int(data.get("version") or 0),
            "name": data.get("name") or "",
            "rating_rule": data.get("rating_rule") or "bands",
            "factor_count": len(data.get("factors") or []),
            "group_count": len(data.get("groups") or []),
            "updated_at": data.get("updated_at"),
            "updated_by": data.get("updated_by"),
        })
    items.sort(key=lambda item: item["version"], reverse=True)
    return items


def save_methodology(
    workspace: Workspace,
    payload: dict,
    *,
    actor: str | None = None,
    save_workspace_revision: bool = True,
) -> dict:
    """Validate and save a methodology, creating a new immutable version on change."""
    normalized = require_valid_methodology(payload)
    with plan_write(workspace):
        current = load_methodology(workspace)
        if current is not None and _strip_meta(current) == _strip_meta(normalized):
            return current
        next_version = (int(current.get("version") or 0) + 1) if current is not None else 1
        record = {
            **copy.deepcopy(normalized),
            "version": next_version,
            "updated_at": _utcnow(),
            "updated_by": actor,
        }
        write_json_atomic(_version_path(workspace, next_version), record)
        write_json_atomic(_methodology_path(workspace), record)
        if save_workspace_revision:
            workspace.save()
        return record


def methodology_response(methodology: dict | None) -> dict:
    """Attach computed effective weights to a methodology payload for API responses."""
    if methodology is None:
        return {"methodology": None, "effective_weights": []}
    return {
        "methodology": methodology,
        "effective_weights": effective_weights(methodology),
    }
