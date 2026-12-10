"""Multi-sheet Excel (.xlsx) import and export for annual audit plans (section 6).

Every sheet is optional so a firm can import only its methodology, only its
assessment data, or both. Export writes the same template with computed columns
appended on ``Units`` (and ignored on re-import), enabling an edit-in-Excel
round trip.

Import is strictly **validate → preview → commit**: nothing is written when any
sheet contains an error, and every problem names its ``sheet``, ``row``, and
``column``.
"""

from __future__ import annotations

import copy
import io
import uuid
from datetime import datetime, timezone
from typing import Any

import fastexcel
import xlsxwriter

from ..workspaces import Workspace, WorkspaceError, write_json_atomic
from . import engine, methodology as meth_mod, store

METHODOLOGY_SHEETS = (
    "Methodology",
    "Ratings",
    "Matrix bands",
    "Rating matrix",
    "Factor groups",
    "Factors",
    "Opinions",
    "Plan line types",
    "Coverage scenarios",
)
ASSESSMENT_SHEETS = (
    "Assessment",
    "Units",
    "Audit history",
    "Top-down",
    "Plan lines",
)

_UNIT_BASE_COLUMNS = {
    "unit id",
    "business group",
    "unit",
    "engagement",
    "description",
    "materiality basis",
    "in scope",
    "rationale",
    "override",
    "override justification",
}
_UNIT_COMPUTED_COLUMNS = {
    "score",
    "computed rating",
    "final rating",
    "last audit",
    "last opinion",
    "years since",
    "due",
    "coverage",
}


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


def _clean_str(value: Any) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    if text.lower() == "none":
        return ""
    return text


def _as_num(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = _clean_str(value)
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _as_int(value: Any) -> int | None:
    num = _as_num(value)
    if num is None or int(num) != num:
        return None
    return int(num)


def _as_bool(value: Any, default: bool = True) -> bool | None:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    text = _clean_str(value).lower()
    if not text:
        return default
    if text in {"yes", "true", "1", "y"}:
        return True
    if text in {"no", "false", "0", "n"}:
        return False
    return None


def _err(sheet: str, row: int | None, column: str | None, message: str) -> dict:
    return {
        "sheet": sheet,
        "row": row,
        "column": column or "",
        "message": message,
    }


def _read_workbook(content: bytes) -> dict[str, tuple[str, list[str], list[dict[str, Any]]]]:
    """Read an xlsx file into ``{sheet_name_lower: (actual_name, headers, rows)}``."""
    try:
        reader = fastexcel.read_excel(content)
    except Exception as error:
        raise WorkspaceError(f"Could not read Excel workbook: {error}") from error

    sheets: dict[str, tuple[str, list[str], list[dict[str, Any]]]] = {}
    for name in reader.sheet_names:
        try:
            sheet = reader.load_sheet_by_name(name, dtype_coercion="coerce")
            df = sheet.to_polars()
        except Exception:
            sheets[name.strip().lower()] = (name, [], [])
            continue
        headers = [str(c).strip() for c in df.columns]
        raw_rows = df.to_dicts()
        norm_rows: list[dict[str, Any]] = []
        for row in raw_rows:
            norm_rows.append({str(k).strip(): v for k, v in row.items()})
        sheets[name.strip().lower()] = (name, headers, norm_rows)
    return sheets


def _row_is_blank(row: dict[str, Any]) -> bool:
    return all(_clean_str(v) == "" for v in row.values())


def _col_get(row: dict[str, Any], *names: str) -> Any:
    lower_map = {k.lower(): v for k, v in row.items()}
    for name in names:
        if name.lower() in lower_map:
            return lower_map[name.lower()]
    return None


# --------------------------------------------------------------- methodology parse
def _parse_methodology_sheets(
    sheets: dict[str, tuple[str, list[str], list[dict[str, Any]]]],
    existing: dict | None,
) -> tuple[dict | None, list[dict]]:
    present = [s for s in METHODOLOGY_SHEETS if s.lower() in sheets]
    if not present:
        return None, []

    errors: list[dict] = []
    base = copy.deepcopy(existing) if existing else {}
    payload: dict[str, Any] = {
        "name": base.get("name") or "",
        "score_formula": base.get("score_formula") or "",
        "rating_rule": base.get("rating_rule") or "bands",
        "override": copy.deepcopy(base.get("override") or {
            "allowed": True, "justification_required": True, "direction": "any",
        }),
        "coverage": copy.deepcopy(base.get("coverage") or {
            "never_audited": "due", "engagement_rating": "highest", "engagement_due": "any_unit_due",
        }),
        "groups": copy.deepcopy(base.get("groups") or []),
        "factors": copy.deepcopy(base.get("factors") or []),
        "ratings": copy.deepcopy(base.get("ratings") or []),
        "opinions": copy.deepcopy(base.get("opinions") if "opinions" in base else meth_mod.DEFAULT_OPINIONS),
        "plan_line_types": copy.deepcopy(
            base.get("plan_line_types") if "plan_line_types" in base else meth_mod.DEFAULT_PLAN_LINE_TYPES
        ),
        "coverage_scenarios": copy.deepcopy(base.get("coverage_scenarios") or []),
    }
    if base.get("matrix_row_group"):
        payload["matrix_row_group"] = base["matrix_row_group"]
    if base.get("matrix_column_group"):
        payload["matrix_column_group"] = base["matrix_column_group"]
    if base.get("matrix_bands"):
        payload["matrix_bands"] = copy.deepcopy(base["matrix_bands"])
    if base.get("rating_matrix"):
        payload["rating_matrix"] = copy.deepcopy(base["rating_matrix"])

    # 1. Methodology settings sheet
    if "methodology" in sheets:
        sname, _, rows = sheets["methodology"]
        for idx, row in enumerate(rows, start=2):
            if _row_is_blank(row):
                continue
            key = _clean_str(_col_get(row, "Setting")).lower()
            val = _col_get(row, "Value")
            if not key:
                errors.append(_err(sname, idx, "Setting", "Setting name is blank."))
                continue
            if key == "name":
                payload["name"] = _clean_str(val)
            elif key == "score_formula":
                payload["score_formula"] = _clean_str(val)
            elif key == "rating_rule":
                payload["rating_rule"] = _clean_str(val).lower()
            elif key == "matrix_row_group":
                payload["matrix_row_group"] = _clean_str(val)
            elif key == "matrix_column_group":
                payload["matrix_column_group"] = _clean_str(val)
            elif key == "override_allowed":
                b = _as_bool(val, True)
                if b is None:
                    errors.append(_err(sname, idx, "Value", f"Invalid boolean '{val}' for override_allowed."))
                else:
                    payload["override"]["allowed"] = b
            elif key == "override_justification_required":
                b = _as_bool(val, True)
                if b is None:
                    errors.append(_err(sname, idx, "Value", f"Invalid boolean '{val}' for override_justification_required."))
                else:
                    payload["override"]["justification_required"] = b
            elif key == "override_direction":
                payload["override"]["direction"] = _clean_str(val).lower()
            elif key == "never_audited":
                payload["coverage"]["never_audited"] = _clean_str(val).lower()
            elif key == "engagement_rating":
                payload["coverage"]["engagement_rating"] = _clean_str(val).lower()
            elif key == "engagement_due":
                payload["coverage"]["engagement_due"] = _clean_str(val).lower()
            else:
                errors.append(_err(sname, idx, "Setting", f"Unknown methodology setting '{key}'."))

    # 2. Factor groups
    if "factor groups" in sheets:
        sname, _, rows = sheets["factor groups"]
        groups: list[dict] = []
        for idx, row in enumerate(rows, start=2):
            if _row_is_blank(row):
                continue
            gid = _clean_str(_col_get(row, "Group ID"))
            gname = _clean_str(_col_get(row, "Name")) or gid
            agg = _clean_str(_col_get(row, "Aggregation")).lower() or "sum"
            if not gid:
                errors.append(_err(sname, idx, "Group ID", "Group ID is required."))
                continue
            groups.append({"id": gid, "name": gname, "aggregation": agg})
        payload["groups"] = groups

    # 3. Factors
    if "factors" in sheets:
        sname, _, rows = sheets["factors"]
        factors: list[dict] = []
        for idx, row in enumerate(rows, start=2):
            if _row_is_blank(row):
                continue
            fid = _clean_str(_col_get(row, "Factor ID"))
            gid = _clean_str(_col_get(row, "Group ID"))
            fname = _clean_str(_col_get(row, "Name")) or fid
            smin = _as_num(_col_get(row, "Scale min"))
            smax = _as_num(_col_get(row, "Scale max"))
            weight_raw = _col_get(row, "Weight")
            weight = _as_num(weight_raw)
            if _clean_str(weight_raw) and weight is None:
                errors.append(_err(sname, idx, "Weight", f"Weight '{weight_raw}' must be numeric."))
            if smin is None:
                errors.append(_err(sname, idx, "Scale min", "Scale min must be numeric."))
            if smax is None:
                errors.append(_err(sname, idx, "Scale max", "Scale max must be numeric."))
            factors.append({
                "id": fid,
                "group": gid,
                "name": fname,
                "scale_min": smin,
                "scale_max": smax,
                "weight": weight,
                "guidance": _clean_str(_col_get(row, "Guidance")),
            })
        payload["factors"] = factors

    # 4. Ratings
    if "ratings" in sheets:
        sname, _, rows = sheets["ratings"]
        ratings: list[dict] = []
        for idx, row in enumerate(rows, start=2):
            if _row_is_blank(row):
                continue
            rid = _clean_str(_col_get(row, "Rating ID"))
            rlabel = _clean_str(_col_get(row, "Label")) or rid
            min_raw = _col_get(row, "Min score")
            min_score = _as_num(min_raw)
            if _clean_str(min_raw) and min_score is None:
                errors.append(_err(sname, idx, "Min score", f"Min score '{min_raw}' must be numeric."))
            cyc_raw = _col_get(row, "Cycle years")
            cyc = _as_int(cyc_raw)
            if cyc is None:
                errors.append(_err(sname, idx, "Cycle years", f"Cycle years '{cyc_raw}' must be an integer."))
            ratings.append({
                "id": rid,
                "label": rlabel,
                "min_score": min_score,
                "cycle_years": cyc,
                "colour": _clean_str(_col_get(row, "Colour", "Color")),
            })
        payload["ratings"] = ratings

    # 5. Matrix bands (optional; matrix rule)
    if "matrix bands" in sheets:
        sname, _, rows = sheets["matrix bands"]
        bands: dict[str, list[dict]] = {"row": [], "column": []}
        for idx, row in enumerate(rows, start=2):
            if _row_is_blank(row):
                continue
            axis = _clean_str(_col_get(row, "Axis")).lower()
            label = _clean_str(_col_get(row, "Band"))
            min_raw = _col_get(row, "Min score")
            min_val = _as_num(min_raw)
            if axis not in ("row", "column"):
                errors.append(_err(sname, idx, "Axis", f"Axis must be 'row' or 'column' (got '{axis}')."))
                continue
            if min_val is None:
                errors.append(_err(sname, idx, "Min score", f"Min score '{min_raw}' must be numeric."))
            bands[axis].append({"band": label, "min_score": min_val})
        payload["matrix_bands"] = bands

    # 6. Rating matrix (optional; matrix rule)
    if "rating matrix" in sheets:
        sname, _, rows = sheets["rating matrix"]
        cells: list[dict] = []
        for idx, row in enumerate(rows, start=2):
            if _row_is_blank(row):
                continue
            cells.append({
                "row_band": _clean_str(_col_get(row, "Row band")),
                "column_band": _clean_str(_col_get(row, "Column band")),
                "rating": _clean_str(_col_get(row, "Rating")),
            })
        payload["rating_matrix"] = cells

    # 7. Opinions
    if "opinions" in sheets:
        _, _, rows = sheets["opinions"]
        payload["opinions"] = [
            _clean_str(_col_get(row, "Opinion"))
            for row in rows
            if _clean_str(_col_get(row, "Opinion"))
        ]

    # 8. Plan line types
    if "plan line types" in sheets:
        _, _, rows = sheets["plan line types"]
        payload["plan_line_types"] = [
            _clean_str(_col_get(row, "Type"))
            for row in rows
            if _clean_str(_col_get(row, "Type"))
        ]

    # 9. Coverage scenarios (optional)
    if "coverage scenarios" in sheets:
        sname, headers, rows = sheets["coverage scenarios"]
        rating_cols = [h for h in headers if h.lower() not in ("scenario id", "name", "active")]
        scenarios: list[dict] = []
        for idx, row in enumerate(rows, start=2):
            if _row_is_blank(row):
                continue
            sid = _clean_str(_col_get(row, "Scenario ID"))
            name_val = _clean_str(_col_get(row, "Name")) or sid
            active_val = _as_bool(_col_get(row, "Active"), False)
            if active_val is None:
                errors.append(_err(sname, idx, "Active", "Active must be yes/no or true/false."))
                active_val = False
            cycles: dict[str, Any] = {}
            for col in rating_cols:
                val = _col_get(row, col)
                if _clean_str(val):
                    cycles[col] = _as_int(val)
            scenarios.append({
                "id": sid,
                "name": name_val,
                "active": active_val,
                "cycle_years": cycles,
            })
        payload["coverage_scenarios"] = scenarios

    # Run full methodology validator and map errors back to sheets.
    normalized, val_errors = meth_mod.validate_methodology(payload)
    for ve in val_errors:
        field = ve["field"]
        if field.startswith("groups"):
            sheet_label = "Factor groups"
        elif field.startswith("factors"):
            sheet_label = "Factors"
        elif field.startswith("ratings"):
            sheet_label = "Ratings"
        elif field.startswith("matrix_bands"):
            sheet_label = "Matrix bands"
        elif field.startswith("rating_matrix"):
            sheet_label = "Rating matrix"
        elif field.startswith("coverage_scenarios"):
            sheet_label = "Coverage scenarios"
        else:
            sheet_label = "Methodology"
        errors.append(_err(sheet_label, None, field, ve["message"]))

    return normalized, errors


# --------------------------------------------------------------- assessment parse
def _parse_frequency_cell(raw_val: Any) -> tuple[str | None, int | None]:
    text = _clean_str(raw_val).lower().replace("-", "_").replace(" ", "_")
    if not text or text == "one_off":
        return "one_off", None
    if text in ("monthly", "quarterly", "semi_annual"):
        return text, None
    count = _as_int(raw_val)
    if count is not None and count >= 1:
        return "custom", count
    return None, None


def _parse_assessment_sheets(
    sheets: dict[str, tuple[str, list[str], list[dict[str, Any]]]],
    methodology: dict,
    *,
    target_year: int | None,
    existing_raw: dict | None,
) -> tuple[dict | None, list[dict]]:
    present = [s for s in ASSESSMENT_SHEETS if s.lower() in sheets]
    if not present:
        return None, []

    errors: list[dict] = []
    year: int | None = target_year
    as_of = str((existing_raw or {}).get("as_of") or "")
    active_scenario_id = (existing_raw or {}).get("active_scenario_id")

    if "assessment" in sheets:
        sname, _, rows = sheets["assessment"]
        for idx, row in enumerate(rows, start=2):
            if _row_is_blank(row):
                continue
            key = _clean_str(_col_get(row, "Setting")).lower()
            val = _col_get(row, "Value")
            if key == "year":
                yr = _as_int(val)
                if yr is None or yr < 1900 or yr > 2200:
                    errors.append(_err(sname, idx, "Value", f"Invalid assessment year '{val}'."))
                else:
                    year = yr
            elif key == "as_of":
                as_of = _clean_str(val)
            elif key == "active_scenario_id":
                active_scenario_id = _clean_str(val) or None
            elif key:
                errors.append(_err(sname, idx, "Setting", f"Unknown assessment setting '{key}'."))

    if year is None:
        errors.append(_err("Assessment", None, "year", "Assessment year is required (supply Assessment sheet or target_year)."))
        return None, errors

    if existing_raw and existing_raw.get("locked"):
        errors.append(_err("Assessment", None, "locked", f"Assessment {year} is locked; unlock it before importing."))
        return None, errors

    factor_by_id = {f["id"]: f for f in methodology.get("factors") or []}
    group_computed_headers = {f"group {g['id'].lower()}" for g in methodology.get("groups") or []}
    rating_ids = [str(r["id"]) for r in methodology.get("ratings") or []]
    opinions = methodology.get("opinions") or []
    opinions_lower = {op.lower(): op for op in opinions}
    plan_line_types = methodology.get("plan_line_types") or []

    units: list[dict] = copy.deepcopy((existing_raw or {}).get("units") or [])
    scores: dict[str, dict] = copy.deepcopy((existing_raw or {}).get("scores") or {})
    history: list[dict] = copy.deepcopy((existing_raw or {}).get("history") or [])
    drivers: list[dict] = copy.deepcopy((existing_raw or {}).get("drivers") or [])
    plan_lines: list[dict] = copy.deepcopy((existing_raw or {}).get("plan_lines") or [])
    deferrals: list[dict] = copy.deepcopy((existing_raw or {}).get("deferrals") or [])

    # 1. Units sheet (replaces unit & score data when provided)
    if "units" in sheets:
        sname, headers, rows = sheets["units"]
        # Identify factor columns and check for unknown columns
        factor_cols: list[tuple[str, str]] = []  # (header_name, factor_id)
        factor_id_lower = {fid.lower(): fid for fid in factor_by_id}
        for header in headers:
            h_low = header.lower()
            if h_low in _UNIT_BASE_COLUMNS or h_low in _UNIT_COMPUTED_COLUMNS or h_low in group_computed_headers:
                continue
            if h_low in factor_id_lower:
                factor_cols.append((header, factor_id_lower[h_low]))
            else:
                errors.append(_err(sname, 1, header, f"Unknown column / factor id '{header}'."))

        new_units: list[dict] = []
        new_scores: dict[str, dict] = {}
        seen_uids: set[str] = set()
        for idx, row in enumerate(rows, start=2):
            if _row_is_blank(row):
                continue
            row_errors_before = len(errors)
            uid = _clean_str(_col_get(row, "Unit ID"))
            uname = _clean_str(_col_get(row, "Unit"))
            bgroup = _clean_str(_col_get(row, "Business group"))
            eng = _clean_str(_col_get(row, "Engagement")) or uname
            desc = _clean_str(_col_get(row, "Description"))
            mat = _clean_str(_col_get(row, "Materiality basis"))
            in_scope_val = _as_bool(_col_get(row, "In scope"), True)

            if not uid:
                errors.append(_err(sname, idx, "Unit ID", "Unit ID is required."))
                continue
            if uid in seen_uids:
                errors.append(_err(sname, idx, "Unit ID", f"Duplicate Unit ID '{uid}'."))
                continue
            seen_uids.add(uid)
            if not uname:
                errors.append(_err(sname, idx, "Unit", f"Unit name is required for '{uid}'."))
            if in_scope_val is None:
                errors.append(_err(sname, idx, "In scope", f"Invalid In scope value for '{uid}'."))
                in_scope_val = True

            factor_vals: dict[str, Any] = {}
            for header, fid in factor_cols:
                raw_v = row.get(header)
                if raw_v is None or _clean_str(raw_v) == "":
                    continue
                num = _as_num(raw_v)
                fdef = factor_by_id[fid]
                if num is None:
                    errors.append(_err(sname, idx, header, f"Score '{raw_v}' must be numeric."))
                elif num < float(fdef["scale_min"]) or num > float(fdef["scale_max"]):
                    errors.append(_err(
                        sname, idx, header,
                        f"Score {num} is outside [{fdef['scale_min']}, {fdef['scale_max']}].",
                    ))
                else:
                    factor_vals[fid] = int(num) if int(num) == num else num

            rationale = _clean_str(_col_get(row, "Rationale"))
            override = _clean_str(_col_get(row, "Override")) or None
            override_just = _clean_str(_col_get(row, "Override justification"))

            if override is not None:
                ov_rule = methodology.get("override") or {}
                if not ov_rule.get("allowed", True):
                    errors.append(_err(sname, idx, "Override", "Overrides are not allowed by this methodology."))
                elif override not in rating_ids:
                    errors.append(_err(sname, idx, "Override", f"Unknown override rating '{override}'."))
                else:
                    if ov_rule.get("justification_required", True) and not override_just:
                        errors.append(_err(
                            sname, idx, "Override justification",
                            f"Override justification is required for unit '{uid}'.",
                        ))
                    if ov_rule.get("direction") == "up_only" and len(errors) == row_errors_before:
                        preview_u = engine.preview_unit(methodology, factors=factor_vals, plan_year=year)
                        comp = preview_u.get("computed_rating")
                        if comp in rating_ids and rating_ids.index(override) >= rating_ids.index(comp):
                            errors.append(_err(
                                sname, idx, "Override",
                                f"Upward-only override policy refuses overriding '{comp}' to '{override}'.",
                            ))

            new_units.append({
                "id": uid,
                "business_group": bgroup,
                "name": uname,
                "engagement": eng,
                "description": desc,
                "materiality_basis": mat,
                "in_scope": bool(in_scope_val),
            })
            prev_notes = (scores.get(uid) or {}).get("factor_notes") or {}
            new_scores[uid] = {
                "factors": factor_vals,
                "factor_notes": copy.deepcopy(prev_notes),
                "rationale": rationale,
                "override": override,
                "override_justification": override_just,
            }
        units = new_units
        scores = new_scores

    unit_ids_set = {str(u["id"]) for u in units}
    unit_by_id = {str(u["id"]): u for u in units}

    # 2. Audit history sheet
    if "audit history" in sheets:
        sname, _, rows = sheets["audit history"]
        new_history: list[dict] = []
        seen_hist: set[tuple[str, int]] = set()
        for idx, row in enumerate(rows, start=2):
            if _row_is_blank(row):
                continue
            uid = _clean_str(_col_get(row, "Unit ID"))
            yr = _as_int(_col_get(row, "Year"))
            op_raw = _clean_str(_col_get(row, "Opinion"))
            eng = _clean_str(_col_get(row, "Engagement"))

            if not uid or uid not in unit_ids_set:
                errors.append(_err(sname, idx, "Unit ID", f"Audit history references unknown Unit ID '{uid}'."))
                continue
            if yr is None or yr < 1900 or yr > 2200:
                errors.append(_err(sname, idx, "Year", f"Invalid audit year '{_col_get(row, 'Year')}'."))
                continue
            if (uid, yr) in seen_hist:
                errors.append(_err(sname, idx, "Year", f"Duplicate audit history row for ({uid}, {yr})."))
                continue
            seen_hist.add((uid, yr))

            opinion = ""
            if op_raw:
                canonical = meth_mod.canonical_opinion(opinions, op_raw)
                if canonical is None:
                    errors.append(_err(
                        sname, idx, "Opinion",
                        f"Unknown opinion '{op_raw}'. Expected one of: "
                        f"{', '.join([*opinions, meth_mod.NOT_RATED])}.",
                    ))
                else:
                    opinion = canonical
            new_history.append({
                "id": _new_id("hist"),
                "unit_id": uid,
                "year": yr,
                "opinion": opinion,
                "engagement": eng,
            })
        history = new_history

    # 3. Top-down drivers sheet
    if "top-down" in sheets:
        sname, _, rows = sheets["top-down"]
        driver_map: dict[str, dict] = {}
        driver_order: list[str] = []
        for idx, row in enumerate(rows, start=2):
            if _row_is_blank(row):
                continue
            did = _clean_str(_col_get(row, "Driver ID"))
            area = _clean_str(_col_get(row, "Area"))
            rf = _clean_str(_col_get(row, "Risk factors"))
            assess = _clean_str(_col_get(row, "Assessment"))
            uid = _clean_str(_col_get(row, "Unit ID"))
            impact = _clean_str(_col_get(row, "Impact"))
            try:
                direction = store.normalize_direction(_clean_str(_col_get(row, "Direction")))
            except WorkspaceError as error:
                errors.append(_err(sname, idx, "Direction", str(error)))
                continue

            if not did:
                errors.append(_err(sname, idx, "Driver ID", "Driver ID is required."))
                continue
            if uid and uid not in unit_ids_set:
                errors.append(_err(sname, idx, "Unit ID", f"Top-down driver '{did}' references unknown Unit ID '{uid}'."))
                continue
            if did not in driver_map:
                driver_map[did] = {
                    "id": did,
                    "area": area,
                    "risk_factors": rf,
                    "assessment": assess,
                    "indicators": [],
                    "impacted_units": [],
                    "sources": [],
                }
                driver_order.append(did)
            if uid:
                driver_map[did]["impacted_units"].append({"unit_id": uid, "impact": impact, "direction": direction})
        drivers = [driver_map[did] for did in driver_order]

    # 4. Plan lines sheet (manual Add and Defer rows)
    if "plan lines" in sheets:
        sname, _, rows = sheets["plan lines"]
        new_lines: list[dict] = []
        new_deferrals: list[dict] = []
        for idx, row in enumerate(rows, start=2):
            if _row_is_blank(row):
                continue
            action = _clean_str(_col_get(row, "Action")).lower()
            eng_title = _clean_str(_col_get(row, "Engagement"))
            ltype = _clean_str(_col_get(row, "Type"))
            uids_raw = _clean_str(_col_get(row, "Unit IDs"))
            uids = [part.strip() for part in uids_raw.split(";") if part.strip()]
            reason = _clean_str(_col_get(row, "Reason"))
            freq_raw = _col_get(row, "Frequency")
            due_days_raw = _col_get(row, "Due days after period")
            entities_raw = _col_get(row, "Entities")
            rec_raw = _col_get(row, "Recurring")
            notes = _clean_str(_col_get(row, "Notes"))

            if action not in ("add", "defer"):
                errors.append(_err(sname, idx, "Action", f"Action must be 'Add' or 'Defer' (got '{action}')."))
                continue
            bad_uids = [u for u in uids if u not in unit_ids_set]
            if bad_uids:
                errors.append(_err(sname, idx, "Unit IDs", f"Unknown Unit ID(s): {', '.join(bad_uids)}."))
                continue

            if action == "defer":
                if not reason:
                    errors.append(_err(sname, idx, "Reason", "A reason is required for a Defer row."))
                    continue
                if not uids and not eng_title:
                    errors.append(_err(sname, idx, "Engagement", "Defer row must specify Engagement or Unit IDs."))
                    continue
                if uids:
                    for uid in uids:
                        new_deferrals.append({
                            "id": _new_id("def"),
                            "unit_id": uid,
                            "engagement": None,
                            "reason": reason,
                            "created_at": _utcnow(),
                            "created_by": "import",
                        })
                else:
                    new_deferrals.append({
                        "id": _new_id("def"),
                        "unit_id": None,
                        "engagement": eng_title,
                        "reason": reason,
                        "created_at": _utcnow(),
                        "created_by": "import",
                    })
                continue

            # Action == Add
            if not eng_title:
                if uids:
                    first = unit_by_id[uids[0]]
                    eng_title = str(first.get("engagement") or first.get("name"))
                else:
                    errors.append(_err(sname, idx, "Engagement", "Engagement title is required."))
                    continue
            default_type = plan_line_types[0] if plan_line_types else "Risk-based"
            resolved_type = ltype or default_type
            if plan_line_types and resolved_type not in plan_line_types:
                errors.append(_err(
                    sname, idx, "Type",
                    f"Unknown plan line type '{resolved_type}'. Expected one of: {', '.join(plan_line_types)}.",
                ))
                continue
            freq, occ_count = _parse_frequency_cell(freq_raw)
            if freq is None:
                errors.append(_err(sname, idx, "Frequency", f"Invalid frequency '{freq_raw}'."))
                continue
            due_days = None
            if _clean_str(due_days_raw):
                due_days = _as_int(due_days_raw)
                if due_days is None or due_days < 0:
                    errors.append(_err(sname, idx, "Due days after period", f"Invalid due days '{due_days_raw}'."))
                    continue
            entities = 1
            if _clean_str(entities_raw):
                ent = _as_int(entities_raw)
                if ent is None or ent < 1:
                    errors.append(_err(sname, idx, "Entities", f"Entities must be a positive integer (got '{entities_raw}')."))
                    continue
                entities = ent
            recurring = _as_bool(rec_raw, False)
            if recurring is None:
                errors.append(_err(sname, idx, "Recurring", f"Recurring must be yes/no (got '{rec_raw}')."))
                continue

            # Risk-based lines tied to units are 'scoped_in'; non-risk-based or
            # outside-universe lines are 'other'.
            is_risk_based = (resolved_type == default_type)
            origin = "scoped_in" if (uids and is_risk_based) else "other"
            if origin == "scoped_in" and not reason:
                errors.append(_err(sname, idx, "Reason", "A reason is required when scoping in units."))
                continue
            line_id = _new_id("pl")
            occurrences = engine.compute_occurrences(
                line_id=line_id,
                title=eng_title,
                year=year,
                frequency=freq,
                occurrence_count=occ_count,
                due_days_after_period=due_days,
            )
            new_lines.append({
                "id": line_id,
                "origin": origin,
                "title": eng_title,
                "type": resolved_type,
                "unit_ids": uids,
                "reason": reason,
                "frequency": freq,
                "occurrence_count": occ_count,
                "due_days_after_period": due_days,
                "occurrences": occurrences,
                "entities": len(occurrences) if freq != "one_off" else (len(uids) or entities),
                "recurring": bool(recurring),
                "notes": notes,
                "status": "planned",
                "cancel_reason": None,
                "created_at": _utcnow(),
                "created_by": "import",
            })
        plan_lines = new_lines
        deferrals = new_deferrals

    staged = {
        "year": year,
        "as_of": as_of,
        "methodology_version": int(methodology.get("version") or 1),
        "carried_from_year": (existing_raw or {}).get("carried_from_year"),
        "locked": False,
        "locked_at": None,
        "locked_by": None,
        "approved_plan_snapshot": None,
        "active_scenario_id": active_scenario_id,
        "units": units,
        "scores": scores,
        "history": history,
        "drivers": drivers,
        "plan_lines": plan_lines,
        "deferrals": deferrals,
        "amendments": list((existing_raw or {}).get("amendments") or []),
        "created_at": (existing_raw or {}).get("created_at") or _utcnow(),
        "updated_at": _utcnow(),
    }
    return staged, errors


# ----------------------------------------------------------- preview & commit
def _stage_import(
    workspace: Workspace,
    content: bytes,
    *,
    target_year: int | None = None,
    methodology_only: bool = False,
) -> dict:
    sheets = _read_workbook(content)
    recognized = [
        name for key, (name, _, _) in sheets.items()
        if key in {s.lower() for s in (*METHODOLOGY_SHEETS, *ASSESSMENT_SHEETS)}
    ]
    if not recognized:
        return {
            "ok": False,
            "errors": [_err("Workbook", None, "", "No recognized audit plan sheets found.")],
            "methodology": None,
            "methodology_change": None,
            "assessment": None,
            "assessment_preview": None,
        }

    existing_meth = meth_mod.load_methodology(workspace)
    parsed_meth, errors = _parse_methodology_sheets(sheets, existing_meth)

    effective_meth = parsed_meth if (parsed_meth is not None and not errors) else existing_meth
    methodology_change = None
    if parsed_meth is not None and not errors:
        if existing_meth is None:
            action = "create"
            next_v = 1
        elif meth_mod._strip_meta(existing_meth) == meth_mod._strip_meta(parsed_meth):
            action = "unchanged"
            next_v = int(existing_meth.get("version") or 1)
        else:
            action = "update"
            next_v = int(existing_meth.get("version") or 0) + 1
        effective_meth = {**parsed_meth, "version": next_v}
        methodology_change = {
            "action": action,
            "version": next_v,
            "name": parsed_meth["name"],
            "rating_rule": parsed_meth["rating_rule"],
            "group_count": len(parsed_meth["groups"]),
            "factor_count": len(parsed_meth["factors"]),
            "effective_weights": meth_mod.effective_weights(parsed_meth),
        }

    staged_assessment = None
    assessment_preview = None
    has_assessment_sheets = any(s.lower() in sheets for s in ASSESSMENT_SHEETS)
    if has_assessment_sheets and not methodology_only:
        # Determine existing assessment if year is known
        peek_year = target_year
        if "assessment" in sheets:
            for row in sheets["assessment"][2]:
                if _clean_str(_col_get(row, "Setting")).lower() == "year":
                    yr = _as_int(_col_get(row, "Value"))
                    if yr is not None:
                        peek_year = yr
        existing_raw = None
        if peek_year is not None and store._assessment_path(workspace, peek_year).is_file():
            existing_raw = store._load_raw(workspace, peek_year)

        # A year that exists keeps the methodology version it is scored under
        # unless the workbook brings a methodology of its own: moving a year
        # onto another version is the explicit upgrade of section 3.8, not a
        # side effect of importing its units.
        assessment_meth = effective_meth
        if existing_raw is not None and parsed_meth is None:
            assessment_meth = store._methodology_for(workspace, existing_raw)

        if assessment_meth is None:
            errors.append(_err(
                "Methodology", None, "",
                "Cannot import assessment data without a valid methodology in the workbook or workspace.",
            ))
        else:
            staged_assessment, assess_errors = _parse_assessment_sheets(
                sheets,
                assessment_meth,
                target_year=target_year,
                existing_raw=existing_raw,
            )
            errors.extend(assess_errors)
            from_version = (
                int(existing_raw["methodology_version"]) if existing_raw is not None else None
            )
            to_version = int(assessment_meth.get("version") or 1)
            if (
                staged_assessment is not None
                and not errors
                and from_version is not None
                and from_version != to_version
            ):
                # Scores the workbook did not restate are carried onto the new
                # version: hold them to it, as the upgrade itself would.
                for problem in store.score_problems(assessment_meth, staged_assessment):
                    errors.append(_err(
                        "Units", None, problem["unit_id"],
                        f"Under methodology v{to_version}, {problem['message']}",
                    ))
            if staged_assessment is not None and not errors:
                after_computed = engine.compute_assessment(assessment_meth, staged_assessment)
                moved_units: list[dict] = []
                units_added = 0
                units_updated = 0
                units_unchanged = 0
                if existing_raw is not None:
                    prev_meth = store._methodology_for(workspace, existing_raw)
                    before_computed = engine.compute_assessment(prev_meth, existing_raw)
                    before_by_id = {u["id"]: u for u in before_computed["units"]}
                    prev_raw_by_id = {u["id"]: u for u in existing_raw.get("units") or []}
                    prev_scores = existing_raw.get("scores") or {}
                    for u_after in after_computed["units"]:
                        uid = u_after["id"]
                        if uid not in before_by_id:
                            units_added += 1
                            moved_units.append({
                                "unit_id": uid,
                                "name": u_after["name"],
                                "action": "added",
                                "before": None,
                                "after": {
                                    "score": u_after["score"],
                                    "final_rating": u_after["final_rating"],
                                    "coverage": u_after["coverage"],
                                },
                            })
                        else:
                            u_before = before_by_id[uid]
                            raw_changed = (
                                prev_raw_by_id[uid] != next(u for u in staged_assessment["units"] if u["id"] == uid)
                                or (prev_scores.get(uid) or {}).get("factors") != u_after["factors"]
                                or (prev_scores.get(uid) or {}).get("override") != u_after["override"]
                            )
                            if raw_changed or u_before["score"] != u_after["score"] or u_before["final_rating"] != u_after["final_rating"]:
                                units_updated += 1
                                moved_units.append({
                                    "unit_id": uid,
                                    "name": u_after["name"],
                                    "action": "updated",
                                    "before": {
                                        "score": u_before["score"],
                                        "final_rating": u_before["final_rating"],
                                        "coverage": u_before["coverage"],
                                    },
                                    "after": {
                                        "score": u_after["score"],
                                        "final_rating": u_after["final_rating"],
                                        "coverage": u_after["coverage"],
                                    },
                                })
                            else:
                                units_unchanged += 1
                else:
                    units_added = len(staged_assessment["units"])
                assessment_preview = {
                    "year": staged_assessment["year"],
                    "action": "update" if existing_raw is not None else "create",
                    "methodology_version_from": from_version,
                    "methodology_version_to": to_version,
                    "units_added": units_added,
                    "units_updated": units_updated,
                    "units_unchanged": units_unchanged,
                    "history_rows": len(staged_assessment["history"]),
                    "drivers_count": len(staged_assessment["drivers"]),
                    "plan_lines_count": len(staged_assessment["plan_lines"]),
                    "deferrals_count": len(staged_assessment["deferrals"]),
                    "moved_units": moved_units,
                    "summary": after_computed["summary"],
                }

    return {
        "ok": len(errors) == 0,
        "errors": errors,
        "recognized_sheets": recognized,
        "methodology": parsed_meth if not errors else None,
        "methodology_change": methodology_change if not errors else None,
        "assessment": staged_assessment if not errors else None,
        "assessment_preview": assessment_preview if not errors else None,
    }


def preview_import(
    workspace: Workspace,
    content: bytes,
    *,
    target_year: int | None = None,
    methodology_only: bool = False,
) -> dict:
    """Validate and preview an Excel import without writing anything."""
    staged = _stage_import(
        workspace, content, target_year=target_year, methodology_only=methodology_only
    )
    return {
        "ok": staged["ok"],
        "errors": staged["errors"],
        "recognized_sheets": staged.get("recognized_sheets") or [],
        "methodology_change": staged["methodology_change"],
        "assessment_preview": staged["assessment_preview"],
    }


def commit_import(
    workspace: Workspace,
    content: bytes,
    *,
    target_year: int | None = None,
    methodology_only: bool = False,
    actor: str | None = None,
) -> dict:
    """Validate and atomically commit an Excel import in one transaction."""
    with meth_mod.plan_write(workspace):
        staged = _stage_import(
            workspace, content, target_year=target_year, methodology_only=methodology_only
        )
        if not staged["ok"]:
            first = staged["errors"][0]
            loc = f"{first['sheet']}" + (f" row {first['row']}" if first.get("row") else "")
            raise WorkspaceError(
                f"Import validation failed ({len(staged['errors'])} error(s)); "
                f"first at {loc}: {first['message']}"
            )

        saved_meth = None
        if staged["methodology"] is not None:
            saved_meth = meth_mod.save_methodology(
                workspace,
                staged["methodology"],
                actor=actor,
                save_workspace_revision=False,
            )

        saved_assessment = None
        if staged["assessment"] is not None:
            assess = staged["assessment"]
            if saved_meth is not None:
                assess["methodology_version"] = int(saved_meth["version"])
            yr = int(assess["year"])
            existed = store._assessment_path(workspace, yr).is_file()
            write_json_atomic(store._assessment_path(workspace, yr), assess)
            change_entry = store._make_change(
                actor=actor,
                source="import",
                entity_type="assessment",
                entity_id=str(yr),
                field="import",
                from_value="existing" if existed else None,
                to_value=f"{len(assess['units'])} units, {len(assess['history'])} history rows",
                reason="Imported from Excel workbook",
            )
            store._append_changes(workspace, yr, [change_entry])
            saved_assessment = store.get_assessment(workspace, yr)

        workspace.save()
        return {
            "ok": True,
            "methodology": saved_meth,
            "methodology_change": staged["methodology_change"],
            "assessment": saved_assessment,
            "assessment_preview": staged["assessment_preview"],
        }


# --------------------------------------------------------------------- export
def _write_methodology_sheets(wb: xlsxwriter.Workbook, methodology: dict) -> None:
    hdr_fmt = wb.add_format({"bold": True, "bg_color": "#E8EEF5", "border": 1})

    # 1. Methodology settings
    ws = wb.add_worksheet("Methodology")
    ws.write_row(0, 0, ["Setting", "Value"], hdr_fmt)
    ov = methodology.get("override") or {}
    cov = methodology.get("coverage") or {}
    settings = [
        ("name", methodology.get("name") or ""),
        ("score_formula", methodology.get("score_formula") or ""),
        ("rating_rule", methodology.get("rating_rule") or "bands"),
    ]
    if methodology.get("rating_rule") == "matrix":
        settings.extend([
            ("matrix_row_group", methodology.get("matrix_row_group") or ""),
            ("matrix_column_group", methodology.get("matrix_column_group") or ""),
        ])
    settings.extend([
        ("override_allowed", "yes" if ov.get("allowed", True) else "no"),
        ("override_justification_required", "yes" if ov.get("justification_required", True) else "no"),
        ("override_direction", ov.get("direction") or "any"),
        ("never_audited", cov.get("never_audited") or "due"),
        ("engagement_rating", cov.get("engagement_rating") or "highest"),
        ("engagement_due", cov.get("engagement_due") or "any_unit_due"),
    ])
    for r_idx, (k, v) in enumerate(settings, start=1):
        ws.write_row(r_idx, 0, [k, v])

    # 2. Ratings
    ws = wb.add_worksheet("Ratings")
    ws.write_row(0, 0, ["Rating ID", "Label", "Min score", "Cycle years", "Colour"], hdr_fmt)
    for r_idx, r in enumerate(methodology.get("ratings") or [], start=1):
        ws.write_row(r_idx, 0, [
            r["id"],
            r["label"],
            r.get("min_score") if methodology.get("rating_rule") == "bands" else "",
            r["cycle_years"],
            r.get("colour") or "",
        ])

    # 3. Matrix bands & Rating matrix (matrix rule only)
    if methodology.get("rating_rule") == "matrix":
        ws = wb.add_worksheet("Matrix bands")
        ws.write_row(0, 0, ["Axis", "Band", "Min score"], hdr_fmt)
        r_idx = 1
        for axis in ("row", "column"):
            for band in (methodology.get("matrix_bands") or {}).get(axis) or []:
                ws.write_row(r_idx, 0, [axis, band["band"], band["min_score"]])
                r_idx += 1

        ws = wb.add_worksheet("Rating matrix")
        ws.write_row(0, 0, ["Row band", "Column band", "Rating"], hdr_fmt)
        for r_idx, cell in enumerate(methodology.get("rating_matrix") or [], start=1):
            ws.write_row(r_idx, 0, [cell["row_band"], cell["column_band"], cell["rating"]])

    # 4. Factor groups
    ws = wb.add_worksheet("Factor groups")
    ws.write_row(0, 0, ["Group ID", "Name", "Aggregation"], hdr_fmt)
    for r_idx, g in enumerate(methodology.get("groups") or [], start=1):
        ws.write_row(r_idx, 0, [g["id"], g["name"], g["aggregation"]])

    # 5. Factors
    ws = wb.add_worksheet("Factors")
    ws.write_row(
        0, 0,
        ["Factor ID", "Group ID", "Name", "Scale min", "Scale max", "Weight", "Guidance"],
        hdr_fmt,
    )
    for r_idx, f in enumerate(methodology.get("factors") or [], start=1):
        ws.write_row(r_idx, 0, [
            f["id"],
            f["group"],
            f["name"],
            f["scale_min"],
            f["scale_max"],
            f["weight"] if f.get("weight") is not None else "",
            f.get("guidance") or "",
        ])

    # 6. Opinions
    ws = wb.add_worksheet("Opinions")
    ws.write_row(0, 0, ["Opinion"], hdr_fmt)
    for r_idx, op in enumerate(methodology.get("opinions") or [], start=1):
        ws.write_row(r_idx, 0, [op])

    # 7. Plan line types
    ws = wb.add_worksheet("Plan line types")
    ws.write_row(0, 0, ["Type"], hdr_fmt)
    for r_idx, pt in enumerate(methodology.get("plan_line_types") or [], start=1):
        ws.write_row(r_idx, 0, [pt])

    # 8. Coverage scenarios (if any)
    scenarios = methodology.get("coverage_scenarios") or []
    if scenarios:
        ws = wb.add_worksheet("Coverage scenarios")
        rating_ids = [r["id"] for r in methodology.get("ratings") or []]
        ws.write_row(0, 0, ["Scenario ID", "Name", "Active", *rating_ids], hdr_fmt)
        for r_idx, sc in enumerate(scenarios, start=1):
            ws.write_row(r_idx, 0, [
                sc["id"],
                sc["name"],
                "yes" if sc.get("active") else "no",
                *[(sc.get("cycle_years") or {}).get(rid, "") for rid in rating_ids],
            ])


def export_methodology_xlsx(methodology: dict) -> bytes:
    """Render a methodology's sheets as an ``.xlsx`` workbook."""
    buf = io.BytesIO()
    with xlsxwriter.Workbook(buf, {"in_memory": True}) as wb:
        _write_methodology_sheets(wb, methodology)
    return buf.getvalue()


def _blank_starter_methodology() -> dict:
    """Minimal valid starter methodology used when generating a template for a
    workspace that has not saved a methodology yet."""
    return {
        "name": "Annual Audit Plan Risk Assessment",
        "groups": [
            {"id": "IR", "name": "Inherent risk", "aggregation": "sum"},
            {"id": "CR", "name": "Control risk", "aggregation": "sum"},
        ],
        "factors": [
            {
                "id": "materiality",
                "group": "IR",
                "name": "Materiality / Criticality",
                "scale_min": 1,
                "scale_max": 10,
                "weight": None,
                "guidance": "7-10 high, 4-6 medium, 1-3 low",
            },
            {
                "id": "operational",
                "group": "IR",
                "name": "Operational risk",
                "scale_min": 1,
                "scale_max": 10,
                "weight": None,
                "guidance": "7-10 high, 4-6 medium, 1-3 low",
            },
            {
                "id": "control_environment",
                "group": "CR",
                "name": "Control environment",
                "scale_min": 1,
                "scale_max": 10,
                "weight": None,
                "guidance": "7-10 weak controls, 4-6 fair, 1-3 strong",
            },
        ],
        "score_formula": "round(IR * 0.8 + CR * 0.2)",
        "rating_rule": "bands",
        "ratings": [
            {"id": "H", "label": "High", "min_score": 14, "cycle_years": 1, "colour": "#DC2626"},
            {"id": "M", "label": "Medium", "min_score": 8, "cycle_years": 3, "colour": "#D97706"},
            {"id": "L", "label": "Low", "min_score": 0, "cycle_years": 5, "colour": "#16A34A"},
        ],
        "override": {"allowed": True, "justification_required": True, "direction": "any"},
        "coverage": {
            "never_audited": "due",
            "engagement_rating": "highest",
            "engagement_due": "any_unit_due",
        },
        "opinions": list(meth_mod.DEFAULT_OPINIONS),
        "plan_line_types": list(meth_mod.DEFAULT_PLAN_LINE_TYPES),
        "coverage_scenarios": [],
    }


def export_template_xlsx(workspace: Workspace, *, year: int | None = None) -> bytes:
    """Generate a blank-data ``.xlsx`` import template ready to fill in.

    If the workspace already has a saved methodology, its exact groups, factors,
    ratings, and factor-ID columns on ``Units`` are pre-filled; otherwise a clean
    editable starter methodology is included so the workbook can be edited and
    imported directly. Includes an ``Instructions`` sheet (ignored on import).
    """
    meth = meth_mod.load_methodology(workspace) or _blank_starter_methodology()
    target_year = int(year) if year is not None else datetime.now(timezone.utc).year

    buf = io.BytesIO()
    with xlsxwriter.Workbook(buf, {"in_memory": True}) as wb:
        hdr_fmt = wb.add_format({"bold": True, "bg_color": "#E8EEF5", "border": 1})
        title_fmt = wb.add_format({"bold": True, "font_size": 12})

        # Instructions sheet (ignored on import)
        ws_info = wb.add_worksheet("Instructions")
        ws_info.set_column(0, 0, 22)
        ws_info.set_column(1, 1, 80)
        ws_info.write(0, 0, "Audit Plan Import Template", title_fmt)
        ws_info.write_row(2, 0, ["Sheet", "What to put here (every sheet is optional)"], hdr_fmt)
        guide_rows = [
            ("Methodology", "Key/value methodology settings (name, score_formula, rating_rule, override & coverage rules)."),
            ("Ratings", "Rating levels ordered highest risk first (Rating ID, Label, Min score for bands, Cycle years, Colour)."),
            ("Factor groups", "Group IDs referenced by score_formula and their aggregation (sum, mean, max, weighted_sum, weighted_mean)."),
            ("Factors", "One row per scoring factor. Each Factor ID becomes a column header on the Units sheet."),
            ("Opinions", "Audit opinion scale ordered best first (used to validate Audit history). "
             "N/A is always accepted for an engagement that issues no rating."),
            ("Plan line types", "Allowed plan line types (e.g. Risk-based, Regulatory, Special, Ad hoc)."),
            ("Assessment", "Assessment year (required when importing data sheets) and optional as_of date."),
            ("Units", "One row per auditable unit. Put numeric factor scores under each Factor ID column. Computed totals/ratings are calculated automatically."),
            ("Audit history", "One row per (Unit ID, Year) audited, with Opinion and optional Engagement."),
            ("Top-down", "Optional strategic/regulatory risk drivers and impacted Unit IDs (repeat driver fields on each row). Direction: increased, decreased or unchanged."),
            ("Plan lines", "Optional manual plan additions (Action = Add) or deferrals (Action = Defer). Due risk-based lines are computed automatically."),
        ]
        for idx, (sname, desc) in enumerate(guide_rows, start=3):
            ws_info.write_row(idx, 0, [sname, desc])

        _write_methodology_sheets(wb, meth)

        # Assessment sheet
        ws_a = wb.add_worksheet("Assessment")
        ws_a.write_row(0, 0, ["Setting", "Value"], hdr_fmt)
        ws_a.write_row(1, 0, ["year", target_year])
        ws_a.write_row(2, 0, ["as_of", ""])

        # Units sheet (blank rows, headed by the methodology's Factor IDs)
        ws_u = wb.add_worksheet("Units")
        factors = meth.get("factors") or []
        unit_headers = [
            "Unit ID",
            "Business group",
            "Unit",
            "Engagement",
            "Description",
            "Materiality basis",
            "In scope",
            *[f["id"] for f in factors],
            "Rationale",
            "Override",
            "Override justification",
        ]
        ws_u.write_row(0, 0, unit_headers, hdr_fmt)
        ws_u.set_column(0, 6, 18)

        # Audit history sheet (blank)
        ws_h = wb.add_worksheet("Audit history")
        ws_h.write_row(0, 0, ["Unit ID", "Year", "Opinion", "Engagement"], hdr_fmt)

        # Top-down sheet (blank)
        ws_t = wb.add_worksheet("Top-down")
        ws_t.write_row(
            0, 0,
            ["Driver ID", "Area", "Risk factors", "Assessment", "Unit ID", "Impact", "Direction"],
            hdr_fmt,
        )

        # Plan lines sheet (blank)
        ws_p = wb.add_worksheet("Plan lines")
        ws_p.write_row(
            0, 0,
            [
                "Action", "Engagement", "Type", "Unit IDs", "Reason",
                "Frequency", "Due days after period", "Entities", "Recurring", "Notes",
            ],
            hdr_fmt,
        )

    return buf.getvalue()


def export_assessment_xlsx(workspace: Workspace, year: int) -> bytes:
    """Render an assessment + its pinned methodology as an ``.xlsx`` workbook.

    Includes computed columns on ``Units`` (which are safely ignored if the
    file is edited in Excel and re-imported).
    """
    data = store.get_assessment(workspace, year)
    meth = data["methodology"]
    buf = io.BytesIO()
    with xlsxwriter.Workbook(buf, {"in_memory": True}) as wb:
        hdr_fmt = wb.add_format({"bold": True, "bg_color": "#E8EEF5", "border": 1})
        comp_fmt = wb.add_format({"bold": True, "bg_color": "#F3F4F6", "border": 1})

        _write_methodology_sheets(wb, meth)

        # Assessment sheet
        ws = wb.add_worksheet("Assessment")
        ws.write_row(0, 0, ["Setting", "Value"], hdr_fmt)
        ws.write_row(1, 0, ["year", data["year"]])
        ws.write_row(2, 0, ["as_of", data.get("as_of") or ""])
        if data.get("active_scenario_id"):
            ws.write_row(3, 0, ["active_scenario_id", data["active_scenario_id"]])

        # Units sheet (editable columns + computed columns)
        ws = wb.add_worksheet("Units")
        factors = meth.get("factors") or []
        groups = meth.get("groups") or []
        editable_headers = [
            "Unit ID",
            "Business group",
            "Unit",
            "Engagement",
            "Description",
            "Materiality basis",
            "In scope",
            *[f["id"] for f in factors],
            "Rationale",
            "Override",
            "Override justification",
        ]
        computed_headers = [
            *[f"Group {g['id']}" for g in groups],
            "Score",
            "Computed rating",
            "Final rating",
            "Last audit",
            "Last opinion",
            "Years since",
            "Due",
            "Coverage",
        ]
        for col_idx, h in enumerate(editable_headers):
            ws.write(0, col_idx, h, hdr_fmt)
        for offset, h in enumerate(computed_headers):
            ws.write(0, len(editable_headers) + offset, h, comp_fmt)

        for r_idx, unit in enumerate(data["units"], start=1):
            fvals = unit.get("factors") or {}
            gtotals = unit.get("group_totals") or {}
            row_vals = [
                unit["id"],
                unit.get("business_group") or "",
                unit.get("name") or "",
                unit.get("engagement") or "",
                unit.get("description") or "",
                unit.get("materiality_basis") or "",
                "yes" if unit.get("in_scope", True) else "no",
                *[fvals.get(f["id"], "") for f in factors],
                unit.get("rationale") or "",
                unit.get("override") or "",
                unit.get("override_justification") or "",
                *[gtotals.get(g["id"], "") if gtotals.get(g["id"]) is not None else "" for g in groups],
                unit["score"] if unit.get("score") is not None else "",
                unit.get("computed_rating") or "",
                unit.get("final_rating") or "",
                unit["last_audit_year"] if unit.get("last_audit_year") is not None else "",
                unit.get("last_audit_opinion") or "",
                unit["years_since"] if unit.get("years_since") is not None else "",
                "yes" if unit.get("due") else "no",
                unit.get("coverage") or "",
            ]
            ws.write_row(r_idx, 0, row_vals)

        # Audit history sheet
        ws = wb.add_worksheet("Audit history")
        ws.write_row(0, 0, ["Unit ID", "Year", "Opinion", "Engagement"], hdr_fmt)
        for r_idx, h in enumerate(data.get("history") or [], start=1):
            ws.write_row(r_idx, 0, [
                h["unit_id"], h["year"], h.get("opinion") or "", h.get("engagement") or "",
            ])

        # Top-down sheet
        ws = wb.add_worksheet("Top-down")
        ws.write_row(
            0, 0,
            ["Driver ID", "Area", "Risk factors", "Assessment", "Unit ID", "Impact", "Direction"],
            hdr_fmt,
        )
        r_idx = 1
        for drv in data.get("drivers") or []:
            impacts = drv.get("impacted_units") or []
            if not impacts:
                ws.write_row(r_idx, 0, [
                    drv["id"], drv.get("area") or "", drv.get("risk_factors") or "",
                    drv.get("assessment") or "", "", "", "",
                ])
                r_idx += 1
            else:
                for imp in impacts:
                    ws.write_row(r_idx, 0, [
                        drv["id"], drv.get("area") or "", drv.get("risk_factors") or "",
                        drv.get("assessment") or "", imp.get("unit_id") or "", imp.get("impact") or "",
                        imp.get("direction") or "",
                    ])
                    r_idx += 1

        # Plan lines sheet (manual scoped_in / other lines + deferrals; due lines are computed)
        ws = wb.add_worksheet("Plan lines")
        ws.write_row(
            0, 0,
            [
                "Action", "Engagement", "Type", "Unit IDs", "Reason",
                "Frequency", "Due days after period", "Entities", "Recurring", "Notes",
            ],
            hdr_fmt,
        )
        r_idx = 1
        for line in data.get("plan_lines") or []:
            if line.get("origin") == "due" or line.get("status") == "cancelled":
                continue
            freq = line.get("frequency") or "one_off"
            freq_out: Any = (
                line.get("occurrence_count") if freq == "custom" else freq.replace("_", "-")
            )
            ws.write_row(r_idx, 0, [
                "Add",
                line.get("title") or "",
                line.get("type") or "",
                ";".join(line.get("unit_ids") or []),
                line.get("reason") or "",
                freq_out,
                line["due_days_after_period"] if line.get("due_days_after_period") is not None else "",
                line.get("entities") if freq == "one_off" and not line.get("unit_ids") else "",
                "yes" if line.get("recurring") else "no",
                line.get("notes") or "",
            ])
            r_idx += 1
        for deferral in data.get("deferrals") or []:
            ws.write_row(r_idx, 0, [
                "Defer",
                deferral.get("engagement") or "",
                "",
                deferral.get("unit_id") or "",
                deferral.get("reason") or "",
                "", "", "", "", "",
            ])
            r_idx += 1

    return buf.getvalue()
