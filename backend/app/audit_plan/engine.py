"""Polars scoring, rating, coverage, plan-line, and scenario computation engine.

Group totals, composite scores, computed ratings, final ratings, last-audit
lookups, years-since counts, due flags, coverage statuses, and auto-generated
due plan lines are always computed here from the methodology, unit scores,
audit history, and deferrals — never stored as authority.
"""

from __future__ import annotations

import calendar
from datetime import date, timedelta
from typing import Any

import polars as pl

from ..workspaces import slugify
from . import formula


def _rating_rank_map(methodology: dict) -> dict[str, int]:
    """Lower rank index = higher risk (ratings are ordered highest-first)."""
    return {
        str(r["id"]): index
        for index, r in enumerate(methodology.get("ratings") or [])
    }


#: The scenario id an assessment stores when the person chose the rating
#: scale's own cycles. Distinct from ``None``, which means "whatever the
#: methodology marks active" — without it the base cycles could not be chosen
#: while a methodology scenario is marked active.
DEFAULT_SCENARIO_ID = "default"


def resolve_scenario_id(methodology: dict, scenario_id: str | None) -> str:
    """The scenario actually in force: an explicit choice, else the one the
    methodology marks active, else the base cycles (``"default"``). A stored
    id the methodology no longer declares falls back to the base cycles."""
    declared = {str(s["id"]): s for s in methodology.get("coverage_scenarios") or []}
    if scenario_id is None:
        active = next((sid for sid, s in declared.items() if s.get("active")), None)
        return active or DEFAULT_SCENARIO_ID
    if str(scenario_id) in declared:
        return str(scenario_id)
    return DEFAULT_SCENARIO_ID


def _cycle_map(methodology: dict, scenario_id: str | None = None) -> dict[str, int]:
    """Cycle years per rating id under the scenario in force."""
    resolved = resolve_scenario_id(methodology, scenario_id)
    for scenario in methodology.get("coverage_scenarios") or []:
        if str(scenario.get("id")) == resolved:
            return {
                str(k): int(v)
                for k, v in (scenario.get("cycle_years") or {}).items()
            }
    return {
        str(r["id"]): int(r["cycle_years"])
        for r in methodology.get("ratings") or []
    }


def _highest_rating(rating_ids: list[str | None], rank_map: dict[str, int]) -> str | None:
    valid = [r for r in rating_ids if r is not None and r in rank_map]
    if not valid:
        return None
    return min(valid, key=lambda r: rank_map[r])


def _band_expr(col_expr: pl.Expr, bands: list[dict], key_field: str) -> pl.Expr:
    """Map a numeric Polars expression onto descending ``min_score`` bands."""
    if not bands:
        return pl.lit(None, dtype=pl.String)
    expr = pl.when(col_expr.is_null()).then(pl.lit(None, dtype=pl.String))
    for band in bands[:-1]:
        expr = expr.when(col_expr >= float(band["min_score"])).then(
            pl.lit(str(band[key_field]))
        )
    lowest = bands[-1]
    return expr.otherwise(pl.lit(str(lowest[key_field])))


def compute_occurrences(
    *,
    line_id: str,
    title: str,
    year: int,
    frequency: str,
    occurrence_count: int | None = None,
    due_days_after_period: int | None = None,
    existing_occurrences: list[dict] | None = None,
) -> list[dict]:
    """Build or synchronize period occurrences for a frequency-based plan line."""
    freq = str(frequency or "one_off").strip().lower()
    if freq == "one_off":
        return []

    existing_by_id = {
        str(o.get("id")): o
        for o in (existing_occurrences or [])
        if isinstance(o, dict) and o.get("id")
    }

    periods: list[tuple[str, str, date | None]] = []
    if freq == "monthly":
        for month in range(1, 13):
            last_day = calendar.monthrange(year, month)[1]
            p_end = date(year, month, last_day)
            label = f"{title} – {p_end.strftime('%b')} {year}"
            periods.append((f"{line_id}:m{month:02d}", label, p_end))
    elif freq == "quarterly":
        for q in range(1, 5):
            end_month = q * 3
            last_day = calendar.monthrange(year, end_month)[1]
            p_end = date(year, end_month, last_day)
            label = f"{title} – Q{q} {year}"
            periods.append((f"{line_id}:q{q}", label, p_end))
    elif freq == "semi_annual":
        for h, end_month in ((1, 6), (2, 12)):
            last_day = calendar.monthrange(year, end_month)[1]
            p_end = date(year, end_month, last_day)
            label = f"{title} – H{h} {year}"
            periods.append((f"{line_id}:h{h}", label, p_end))
    elif freq == "custom":
        count = max(1, int(occurrence_count or 1))
        for idx in range(1, count + 1):
            label = f"{title} – #{idx} ({year})"
            periods.append((f"{line_id}:p{idx:02d}", label, None))

    out: list[dict] = []
    for occ_id, label, period_end in periods:
        prev = existing_by_id.get(occ_id) or {}
        due_date: str | None = None
        if period_end is not None and due_days_after_period is not None:
            due_date = (period_end + timedelta(days=int(due_days_after_period))).isoformat()
        out.append({
            "id": occ_id,
            "label": label,
            "period_end": period_end.isoformat() if period_end else None,
            "due_date": due_date,
            "status": str(prev.get("status") or "planned"),
            "cancel_reason": str(prev.get("cancel_reason") or "") or None,
            "cancelled_by": prev.get("cancelled_by"),
            "cancelled_at": prev.get("cancelled_at"),
            "linked_workspace_id": prev.get("linked_workspace_id"),
        })
    return out


def compute_units_frame(
    methodology: dict,
    *,
    plan_year: int,
    units: list[dict],
    scores: dict[str, dict],
    history: list[dict],
    deferrals: list[dict] | None = None,
    plan_lines: list[dict] | None = None,
    scenario_id: str | None = None,
) -> pl.DataFrame:
    """Compute all derived unit metrics in Polars.

    Returns a Polars DataFrame containing unit identifiers, group totals
    (``group_<id>``), ``score``, ``computed_rating``, ``override``,
    ``final_rating``, ``last_audit_year``, ``last_audit_opinion``,
    ``years_since``, ``cycle_years``, ``due``, ``deferred``, ``scoped_in``,
    and ``coverage``.
    """
    groups = methodology.get("groups") or []
    factors = methodology.get("factors") or []
    factors_by_group: dict[str, list[dict]] = {g["id"]: [] for g in groups}
    for factor in factors:
        factors_by_group.setdefault(factor["group"], []).append(factor)

    cycle_by_rating = _cycle_map(methodology, scenario_id=scenario_id)
    never_audited = str(
        (methodology.get("coverage") or {}).get("never_audited") or "due"
    )
    engagement_due_mode = str(
        (methodology.get("coverage") or {}).get("engagement_due") or "any_unit_due"
    )

    if not units:
        schema: dict[str, Any] = {
            "unit_id": pl.String,
            "business_group": pl.String,
            "name": pl.String,
            "engagement": pl.String,
            "in_scope": pl.Boolean,
        }
        for f in factors:
            schema[f"__f_{f['id']}"] = pl.Float64
        for g in groups:
            schema[f"group_{g['id']}"] = pl.Float64
        schema.update({
            "score": pl.Float64,
            "computed_rating": pl.String,
            "override": pl.String,
            "override_justification": pl.String,
            "final_rating": pl.String,
            "last_audit_year": pl.Int64,
            "last_audit_opinion": pl.String,
            "years_since": pl.Int64,
            "cycle_years": pl.Int64,
            "due": pl.Boolean,
            "deferred": pl.Boolean,
            "scoped_in": pl.Boolean,
            "coverage": pl.String,
        })
        return pl.DataFrame(schema=schema)

    # 1. Build base input rows
    rows: list[dict[str, Any]] = []
    for unit in units:
        uid = str(unit["id"])
        score_rec = scores.get(uid) or {}
        factor_vals = score_rec.get("factors") or {}
        eng = str(unit.get("engagement") or "").strip() or str(unit.get("name") or uid)
        override_val = str(score_rec.get("override") or "").strip() or None
        row: dict[str, Any] = {
            "unit_id": uid,
            "business_group": str(unit.get("business_group") or ""),
            "name": str(unit.get("name") or ""),
            "engagement": eng,
            "in_scope": bool(unit.get("in_scope", True)),
            "override": override_val,
            "override_justification": str(score_rec.get("override_justification") or ""),
        }
        for factor in factors:
            raw_v = factor_vals.get(factor["id"])
            row[f"__f_{factor['id']}"] = None if raw_v is None else float(raw_v)
        rows.append(row)

    df = pl.DataFrame(rows, infer_schema_length=None)
    # Ensure strict types even when all values in a column are None.
    casts = [
        pl.col("override").cast(pl.String),
        pl.col("override_justification").cast(pl.String),
        pl.col("in_scope").cast(pl.Boolean),
    ] + [pl.col(f"__f_{f['id']}").cast(pl.Float64) for f in factors]
    df = df.with_columns(casts)

    # 2. Compute group totals in Polars
    group_exprs: list[pl.Expr] = []
    group_col_map: dict[str, str] = {}
    for group in groups:
        gid = group["id"]
        gcol = f"group_{gid}"
        group_col_map[gid] = gcol
        g_factors = factors_by_group.get(gid) or []
        f_cols = [pl.col(f"__f_{f['id']}") for f in g_factors]
        any_null = pl.any_horizontal([c.is_null() for c in f_cols])
        agg = group["aggregation"]
        if agg == "sum":
            agg_expr = pl.sum_horizontal(f_cols)
        elif agg == "mean":
            agg_expr = pl.mean_horizontal(f_cols)
        elif agg == "max":
            agg_expr = pl.max_horizontal(f_cols)
        elif agg == "weighted_sum":
            weighted = [pl.col(f"__f_{f['id']}") * float(f["weight"]) for f in g_factors]
            agg_expr = pl.sum_horizontal(weighted)
        elif agg == "weighted_mean":
            total_w = sum(float(f["weight"]) for f in g_factors)
            weighted = [pl.col(f"__f_{f['id']}") * float(f["weight"]) for f in g_factors]
            agg_expr = pl.sum_horizontal(weighted) / total_w
        else:
            agg_expr = pl.lit(None, dtype=pl.Float64)
        group_exprs.append(
            pl.when(any_null).then(None).otherwise(agg_expr.cast(pl.Float64)).alias(gcol)
        )
    df = df.with_columns(group_exprs)

    # 3. Compute score via AST-compiled Polars expression
    score_formula = str(methodology.get("score_formula") or "").strip()
    if score_formula:
        score_expr = formula.to_polars_expr(score_formula, group_col_map).alias("score")
    else:
        score_expr = pl.lit(None, dtype=pl.Float64).alias("score")
    df = df.with_columns(score_expr)

    # 4. Compute rating (bands or matrix)
    rating_rule = str(methodology.get("rating_rule") or "bands")
    if rating_rule == "bands":
        ratings = methodology.get("ratings") or []
        df = df.with_columns(
            _band_expr(pl.col("score"), ratings, "id").alias("computed_rating")
        )
    elif rating_rule == "matrix":
        row_col = group_col_map[methodology["matrix_row_group"]]
        col_col = group_col_map[methodology["matrix_column_group"]]
        mbands = methodology.get("matrix_bands") or {}
        df = df.with_columns(
            _band_expr(pl.col(row_col), mbands.get("row") or [], "band").alias("__row_band"),
            _band_expr(pl.col(col_col), mbands.get("column") or [], "band").alias("__col_band"),
        )
        matrix_rows = methodology.get("rating_matrix") or []
        matrix_df = pl.DataFrame(
            {
                "__row_band": [str(c["row_band"]) for c in matrix_rows],
                "__col_band": [str(c["column_band"]) for c in matrix_rows],
                "computed_rating": [str(c["rating"]) for c in matrix_rows],
            },
            schema={"__row_band": pl.String, "__col_band": pl.String, "computed_rating": pl.String},
        )
        df = df.join(matrix_df, on=["__row_band", "__col_band"], how="left").drop(
            ["__row_band", "__col_band"]
        )
    else:
        df = df.with_columns(pl.lit(None, dtype=pl.String).alias("computed_rating"))

    # 5. Final rating (override takes precedence over computed_rating)
    df = df.with_columns(
        pl.when(pl.col("override").is_not_null() & (pl.col("override") != ""))
        .then(pl.col("override"))
        .otherwise(pl.col("computed_rating"))
        .alias("final_rating")
    )

    # 6. Audit history lookup (strictly prior to plan_year)
    prior_history = [
        {
            "unit_id": str(h["unit_id"]),
            "last_audit_year": int(h["year"]),
            "last_audit_opinion": str(h.get("opinion") or ""),
        }
        for h in (history or [])
        if h.get("unit_id") is not None
        and h.get("year") is not None
        and int(h["year"]) < int(plan_year)
    ]
    if prior_history:
        hist_df = (
            pl.DataFrame(
                prior_history,
                schema={
                    "unit_id": pl.String,
                    "last_audit_year": pl.Int64,
                    "last_audit_opinion": pl.String,
                },
            )
            .sort("last_audit_year", descending=True)
            .group_by("unit_id", maintain_order=True)
            .first()
        )
        df = df.join(hist_df, on="unit_id", how="left")
    else:
        df = df.with_columns(
            pl.lit(None, dtype=pl.Int64).alias("last_audit_year"),
            pl.lit(None, dtype=pl.String).alias("last_audit_opinion"),
        )

    # 7. Years since & cycle years
    cycle_df = pl.DataFrame(
        {
            "final_rating": list(cycle_by_rating.keys()),
            "cycle_years": [int(v) for v in cycle_by_rating.values()],
        },
        schema={"final_rating": pl.String, "cycle_years": pl.Int64},
    )
    df = df.join(cycle_df, on="final_rating", how="left").with_columns(
        pl.when(pl.col("last_audit_year").is_not_null())
        .then(pl.lit(int(plan_year), dtype=pl.Int64) - pl.col("last_audit_year"))
        .otherwise(pl.lit(None, dtype=pl.Int64))
        .alias("years_since")
    )

    # 8. Unit-level due calculation
    never_due_lit = pl.lit(never_audited == "due", dtype=pl.Boolean)
    unit_due_expr = (
        pl.when(~pl.col("in_scope") | pl.col("final_rating").is_null() | pl.col("cycle_years").is_null())
        .then(pl.lit(False))
        .when(pl.col("last_audit_year").is_null())
        .then(never_due_lit)
        .otherwise(pl.col("years_since") >= pl.col("cycle_years"))
    )
    df = df.with_columns(unit_due_expr.alias("__unit_due"))

    if engagement_due_mode == "all_units_due":
        # Engagement is due only if every in-scope unit in that engagement is due.
        eng_all = (
            df.filter(pl.col("in_scope"))
            .group_by("engagement")
            .agg(pl.col("__unit_due").all().alias("__eng_all_due"))
        )
        df = df.join(eng_all, on="engagement", how="left").with_columns(
            (pl.col("__unit_due") & pl.col("__eng_all_due").fill_null(False)).alias("due")
        ).drop(["__unit_due", "__eng_all_due"])
    else:
        df = df.rename({"__unit_due": "due"})

    # 9. Deferrals & manual scope-ins
    deferred_unit_ids: set[str] = set()
    deferred_engagements: set[str] = set()
    for d in deferrals or []:
        if d.get("unit_id"):
            deferred_unit_ids.add(str(d["unit_id"]))
        if d.get("engagement"):
            deferred_engagements.add(str(d["engagement"]))

    scoped_in_unit_ids: set[str] = set()
    for line in plan_lines or []:
        if line.get("status") == "cancelled":
            continue
        if line.get("origin") == "scoped_in":
            for uid in line.get("unit_ids") or []:
                scoped_in_unit_ids.add(str(uid))

    df = df.with_columns(
        (
            pl.col("due")
            & (
                pl.col("unit_id").is_in(list(deferred_unit_ids))
                | pl.col("engagement").is_in(list(deferred_engagements))
            )
        ).alias("deferred"),
        (
            pl.col("in_scope") & pl.col("unit_id").is_in(list(scoped_in_unit_ids))
        ).alias("scoped_in"),
    )

    # 10. Coverage status
    is_planned = (pl.col("due") & ~pl.col("deferred")) | pl.col("scoped_in")
    df = df.with_columns(
        pl.when(~pl.col("in_scope"))
        .then(pl.lit("out_of_scope"))
        .when(is_planned)
        .then(pl.lit("planned"))
        .when(pl.col("last_audit_year") == (int(plan_year) - 1))
        .then(pl.lit("covered_last_year"))
        .otherwise(pl.lit("subsequent"))
        .alias("coverage")
    )
    return df


def compute_assessment(
    methodology: dict,
    assessment: dict,
    *,
    scenario_id: str | None = None,
) -> dict:
    """Compute the full derived view of an assessment: unit rows, summary counts,
    auto-generated due plan lines (clubbing only due units per engagement),
    merged plan lines, and deferred lines.
    """
    plan_year = int(assessment["year"])
    units = list(assessment.get("units") or [])
    scores = dict(assessment.get("scores") or {})
    history = list(assessment.get("history") or [])
    deferrals = list(assessment.get("deferrals") or [])
    manual_lines = list(assessment.get("plan_lines") or [])
    effective_scenario = resolve_scenario_id(
        methodology,
        scenario_id if scenario_id is not None else assessment.get("active_scenario_id"),
    )

    df = compute_units_frame(
        methodology,
        plan_year=plan_year,
        units=units,
        scores=scores,
        history=history,
        deferrals=deferrals,
        plan_lines=manual_lines,
        scenario_id=effective_scenario,
    )

    groups = methodology.get("groups") or []
    rank_map = _rating_rank_map(methodology)
    unit_by_id = {str(u["id"]): u for u in units}
    computed_by_id: dict[str, dict] = {}
    computed_units: list[dict] = []

    for row in df.to_dicts():
        uid = row["unit_id"]
        unit = unit_by_id[uid]
        score_rec = scores.get(uid) or {}
        group_totals = {g["id"]: row.get(f"group_{g['id']}") for g in groups}
        item = {
            "id": uid,
            "business_group": unit.get("business_group") or "",
            "name": unit.get("name") or "",
            "engagement": row["engagement"],
            "description": unit.get("description") or "",
            "materiality_basis": unit.get("materiality_basis") or "",
            "in_scope": bool(row["in_scope"]),
            "factors": dict(score_rec.get("factors") or {}),
            "factor_notes": dict(score_rec.get("factor_notes") or {}),
            "rationale": str(score_rec.get("rationale") or ""),
            "group_totals": group_totals,
            "score": row["score"],
            "computed_rating": row["computed_rating"],
            "override": row["override"],
            "override_justification": row["override_justification"],
            "final_rating": row["final_rating"],
            "last_audit_year": row["last_audit_year"],
            "last_audit_opinion": row["last_audit_opinion"],
            "years_since": row["years_since"],
            "cycle_years": row["cycle_years"],
            "due": bool(row["due"]),
            "deferred": bool(row["deferred"]),
            "scoped_in": bool(row["scoped_in"]),
            "coverage": row["coverage"],
        }
        computed_units.append(item)
        computed_by_id[uid] = item

    # Auto-generated due plan lines: club ONLY due, non-deferred units sharing an
    # engagement name. Units already placed into a manual active scoped_in line
    # aren't duplicated into a second due line.
    claimed_by_manual: set[str] = set()
    for line in manual_lines:
        if line.get("status") != "cancelled" and line.get("origin") == "scoped_in":
            claimed_by_manual.update(str(u) for u in (line.get("unit_ids") or []))

    due_by_engagement: dict[str, list[dict]] = {}
    for item in computed_units:
        if item["due"] and not item["deferred"] and item["id"] not in claimed_by_manual:
            due_by_engagement.setdefault(item["engagement"], []).append(item)

    default_line_type = (methodology.get("plan_line_types") or ["Risk-based"])[0]
    due_lines: list[dict] = []
    for eng_name, members in due_by_engagement.items():
        member_ids = [m["id"] for m in members]
        last_years = [m["last_audit_year"] for m in members if m["last_audit_year"] is not None]
        due_lines.append({
            "id": f"due:{slugify(eng_name)}",
            "origin": "due",
            "title": eng_name,
            "type": default_line_type,
            "unit_ids": member_ids,
            "unit_names": [m["name"] for m in members],
            "unit_count": len(member_ids),
            "rating": _highest_rating([m["final_rating"] for m in members], rank_map),
            "last_audit_year": min(last_years) if last_years else None,
            "reason": "Due under coverage cycle",
            "frequency": "one_off",
            "occurrence_count": None,
            "due_days_after_period": None,
            "occurrences": [],
            "entities": len(member_ids),
            "recurring": False,
            "notes": "",
            "status": "planned",
        })

    # Sort due lines by risk rating (highest first), then title
    due_lines.sort(
        key=lambda l: (rank_map.get(str(l["rating"]), 999), l["title"].lower())
    )

    # Enrich manual plan lines (scoped_in and other) with computed rating & occurrences
    enriched_manual: list[dict] = []
    for raw_line in manual_lines:
        unit_ids = [str(u) for u in (raw_line.get("unit_ids") or []) if str(u) in computed_by_id]
        members = [computed_by_id[u] for u in unit_ids]
        last_years = [m["last_audit_year"] for m in members if m["last_audit_year"] is not None]
        frequency = str(raw_line.get("frequency") or "one_off")
        occurrences = compute_occurrences(
            line_id=str(raw_line["id"]),
            title=str(raw_line.get("title") or ""),
            year=plan_year,
            frequency=frequency,
            occurrence_count=raw_line.get("occurrence_count"),
            due_days_after_period=raw_line.get("due_days_after_period"),
            existing_occurrences=raw_line.get("occurrences"),
        )
        if frequency != "one_off":
            entities = len(occurrences)
        elif unit_ids:
            entities = len(unit_ids)
        else:
            entities = int(raw_line.get("entities") or 1)
        enriched_manual.append({
            **raw_line,
            "unit_ids": unit_ids,
            "unit_names": [m["name"] for m in members],
            "unit_count": len(unit_ids),
            "rating": _highest_rating([m["final_rating"] for m in members], rank_map) if unit_ids else None,
            "last_audit_year": min(last_years) if last_years else None,
            "frequency": frequency,
            "occurrences": occurrences,
            "entities": entities,
            "status": str(raw_line.get("status") or "planned"),
        })

    # Deferred summary items so the committee sees what the rule asked for and what was deferred
    deferred_items: list[dict] = []
    for deferral in deferrals:
        d_uid = deferral.get("unit_id")
        d_eng = deferral.get("engagement")
        affected = [
            item for item in computed_units
            if item["deferred"]
            and ((d_uid and item["id"] == d_uid) or (d_eng and item["engagement"] == d_eng))
        ]
        deferred_items.append({
            **deferral,
            "unit_ids": [a["id"] for a in affected],
            "unit_names": [a["name"] for a in affected],
            "rating": _highest_rating([a["final_rating"] for a in affected], rank_map),
        })

    all_plan_lines = due_lines + enriched_manual

    # Summary counts
    rating_counts = {str(r["id"]): 0 for r in methodology.get("ratings") or []}
    override_counts = {str(r["id"]): 0 for r in methodology.get("ratings") or []}
    coverage_counts = {
        "planned": 0,
        "covered_last_year": 0,
        "subsequent": 0,
        "out_of_scope": 0,
    }
    in_scope_count = 0
    due_count = 0
    for item in computed_units:
        coverage_counts[item["coverage"]] = coverage_counts.get(item["coverage"], 0) + 1
        if not item["in_scope"]:
            continue
        in_scope_count += 1
        if item["due"]:
            due_count += 1
        fr = item["final_rating"]
        if fr in rating_counts:
            rating_counts[fr] += 1
            if item["override"]:
                override_counts[fr] += 1

    active_lines = [l for l in all_plan_lines if l.get("status") != "cancelled"]
    summary = {
        "year": plan_year,
        "total_units": len(computed_units),
        "in_scope_units": in_scope_count,
        "due_units": due_count,
        "deferred_units": sum(1 for item in computed_units if item["deferred"]),
        "rating_counts": rating_counts,
        "override_counts": override_counts,
        "coverage_counts": coverage_counts,
        "planned_lines": len(active_lines),
        "due_lines": len(due_lines),
        "scoped_in_lines": sum(1 for l in active_lines if l["origin"] == "scoped_in"),
        "other_lines": sum(1 for l in active_lines if l["origin"] == "other"),
        "cancelled_lines": sum(1 for l in all_plan_lines if l.get("status") == "cancelled"),
        "deferred_count": len(deferrals),
    }

    return {
        "units": computed_units,
        "plan_lines": all_plan_lines,
        "deferrals": deferred_items,
        "summary": summary,
        "active_scenario_id": effective_scenario,
        "cycle_years": _cycle_map(methodology, scenario_id=effective_scenario),
    }


def preview_unit(
    methodology: dict,
    *,
    factors: dict[str, float | int | None],
    plan_year: int = 2026,
    last_audit_year: int | None = None,
    override: str | None = None,
    override_justification: str = "",
) -> dict:
    """Compute a single worked-example row through the real Polars engine."""
    history = (
        [{"id": "h1", "unit_id": "sample", "year": int(last_audit_year), "opinion": ""}]
        if last_audit_year is not None
        else []
    )
    computed = compute_assessment(
        methodology,
        {
            "year": int(plan_year),
            "units": [
                {
                    "id": "sample",
                    "business_group": "Sample",
                    "name": "Worked example",
                    "engagement": "Worked example",
                    "in_scope": True,
                }
            ],
            "scores": {
                "sample": {
                    "factors": factors,
                    "override": override,
                    "override_justification": override_justification,
                }
            },
            "history": history,
            "plan_lines": [],
            "deferrals": [],
        },
    )
    return computed["units"][0]


def compare_scenarios(methodology: dict, assessment: dict) -> list[dict]:
    """Evaluate the same assessment ratings under the base cycle and every named
    coverage scenario so the firm can compare plan size before settling (section 3.6).
    """
    active_id = resolve_scenario_id(methodology, assessment.get("active_scenario_id"))
    base_cycles = {str(r["id"]): int(r["cycle_years"]) for r in methodology.get("ratings") or []}
    base_res = compute_assessment(methodology, assessment, scenario_id=DEFAULT_SCENARIO_ID)
    results: list[dict] = [
        {
            "id": DEFAULT_SCENARIO_ID,
            "name": "Methodology default",
            "cycle_years": base_cycles,
            "active": active_id == DEFAULT_SCENARIO_ID,
            "due_units": base_res["summary"]["due_units"],
            "planned_units": base_res["summary"]["coverage_counts"]["planned"],
            "due_lines": base_res["summary"]["due_lines"],
            "planned_lines": base_res["summary"]["planned_lines"],
            "coverage_counts": base_res["summary"]["coverage_counts"],
        }
    ]
    for scenario in methodology.get("coverage_scenarios") or []:
        sid = scenario["id"]
        res = compute_assessment(methodology, assessment, scenario_id=sid)
        is_active = active_id == sid
        results.append({
            "id": sid,
            "name": scenario["name"],
            "cycle_years": dict(scenario.get("cycle_years") or {}),
            "active": is_active,
            "due_units": res["summary"]["due_units"],
            "planned_units": res["summary"]["coverage_counts"]["planned"],
            "due_lines": res["summary"]["due_lines"],
            "planned_lines": res["summary"]["planned_lines"],
            "coverage_counts": res["summary"]["coverage_counts"],
        })
    return results
