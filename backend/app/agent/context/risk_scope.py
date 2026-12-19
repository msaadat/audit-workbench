"""Context scope builder for the ``risk.universe`` preset (§5.2, §5.3).

Packages the methodology (including factor scoring guidance), every in-scope
auditable unit compactly (with rich ``lexical_text`` so large universes narrow
by lexical relevance to the auditor's instruction), current top-down drivers,
any attached workspace documents, and the auditor's instruction.
"""

from __future__ import annotations

from collections.abc import Iterable

from ... import document_analysis
from ...audit_plan import store as plan_store
from ...workspaces import Workspace
from .adapters import instruction_candidates
from .document_intelligence import (
    DocumentIntelligenceRequest,
    DocumentIntelligenceResult,
    document_intelligence_candidates,
)
from .model import ContextManifest
from .resolver import ContextCandidate, ContextScope

RISK_METHODOLOGY_SOURCE_ID = "methodology"
RISK_UNIVERSE_SOURCE_ID = "universe"
RISK_DRIVERS_SOURCE_ID = "drivers"
RISK_DOCUMENT_READINGS_SOURCE_ID = "document_readings"
RISK_DOCUMENTS_SOURCE_ID = "documents"
RISK_INSTRUCTION_SOURCE_ID = "instruction"

RISK_READING_FIELDS: tuple[str, ...] = (
    "executive_summary",
    "developments",
    "outlook",
    "uncertainties",
    "risk_drivers",
    "supporting_excerpts",
)


def _compact_methodology(methodology: dict) -> dict:
    return {
        "name": methodology.get("name"),
        "version": methodology.get("version"),
        "rating_rule": methodology.get("rating_rule"),
        "score_formula": methodology.get("score_formula"),
        "groups": [
            {
                "id": g["id"],
                "name": g["name"],
                "aggregation": g["aggregation"],
            }
            for g in methodology.get("groups") or []
        ],
        "factors": [
            {
                "id": f["id"],
                "group": f["group"],
                "name": f["name"],
                "scale_min": f["scale_min"],
                "scale_max": f["scale_max"],
                **({"weight": f["weight"]} if f.get("weight") is not None else {}),
                **({"guidance": f["guidance"]} if f.get("guidance") else {}),
            }
            for f in methodology.get("factors") or []
        ],
        "ratings": [
            {
                "id": r["id"],
                "label": r["label"],
                **(
                    {"min_score": r["min_score"]}
                    if methodology.get("rating_rule") == "bands"
                    else {}
                ),
                "cycle_years": r["cycle_years"],
            }
            for r in methodology.get("ratings") or []
        ],
        # Under a matrix rule the rating is read off two group totals; without
        # these the model cannot tell what a score change does to a rating,
        # and the validator cannot check an override against it.
        **(
            {
                key: methodology.get(key)
                for key in (
                    "matrix_row_group",
                    "matrix_column_group",
                    "matrix_bands",
                    "rating_matrix",
                )
            }
            if methodology.get("rating_rule") == "matrix"
            else {}
        ),
        "override": methodology.get("override") or {},
    }


def _compact_unit(unit: dict) -> dict:
    return {
        "id": unit["id"],
        "name": unit["name"],
        "business_group": unit.get("business_group") or "",
        "engagement": unit.get("engagement") or "",
        "description": unit.get("description") or "",
        "materiality_basis": unit.get("materiality_basis") or "",
        "factors": dict(unit.get("factors") or {}),
        "score": unit.get("score"),
        "computed_rating": unit.get("computed_rating"),
        "override": unit.get("override"),
        "final_rating": unit.get("final_rating"),
        "rationale": unit.get("rationale") or "",
        "last_audit_year": unit.get("last_audit_year"),
        "last_audit_opinion": unit.get("last_audit_opinion"),
        "coverage": unit.get("coverage"),
    }


def _unit_lexical_text(unit: dict) -> str:
    return " ".join(
        part
        for part in (
            unit.get("id"),
            unit.get("name"),
            unit.get("business_group"),
            unit.get("engagement"),
            unit.get("description"),
            unit.get("materiality_basis"),
            unit.get("rationale"),
        )
        if part
    )


def risk_universe_scope_with_intelligence(
    workspace: Workspace,
    *,
    year: int,
    instruction: str,
    document_ids: Iterable[str] = (),
) -> tuple[ContextScope, list[dict], DocumentIntelligenceResult]:
    """Build the ``risk.universe`` context scope and return ``(scope, in_scope_units, intelligence)``."""
    data = plan_store.get_assessment(workspace, int(year))
    meth = data["methodology"]
    in_scope_units = [u for u in data["units"] if u.get("in_scope", True)]

    meth_payload = _compact_methodology(meth)
    meth_candidates = (
        ContextCandidate(
            source_ref=f"audit_plan:methodology:v{meth.get('version', 1)}",
            source=meth_payload,
            representations={"universe_record": meth_payload},
            metadata={"version": meth.get("version", 1)},
        ),
    )

    unit_candidates = tuple(
        ContextCandidate(
            source_ref=f"unit:{unit['id']}",
            source=_compact_unit(unit),
            representations={"universe_record": _compact_unit(unit)},
            metadata={
                "unit_id": unit["id"],
                "business_group": unit.get("business_group") or "",
                "final_rating": unit.get("final_rating") or "",
            },
            lexical_text=_unit_lexical_text(unit),
        )
        for unit in in_scope_units
    )

    driver_candidates = tuple(
        ContextCandidate(
            source_ref=f"driver:{drv.get('id')}",
            source=drv,
            representations={
                "universe_record": {
                    "id": drv.get("id"),
                    "area": drv.get("area") or "",
                    "risk_factors": drv.get("risk_factors") or "",
                    "assessment": drv.get("assessment") or "",
                    "indicators": drv.get("indicators") or [],
                    "impacted_units": drv.get("impacted_units") or [],
                    "sources": drv.get("sources") or [],
                }
            },
            metadata={"driver_id": str(drv.get("id") or "")},
        )
        for drv in data.get("drivers") or []
    )

    clean_doc_ids = tuple(
        dict.fromkeys(str(doc_id or "").strip() for doc_id in document_ids if str(doc_id or "").strip())
    )
    if clean_doc_ids:
        reading_candidates, doc_candidates, doc_intel = document_intelligence_candidates(
            workspace,
            DocumentIntelligenceRequest(
                document_ids=clean_doc_ids,
                profile=document_analysis.ANNUAL_PLANNING,
                include=RISK_READING_FIELDS,
                fallback="raw_pages",
                excerpt_query=str(instruction or "").strip() or None,
                purpose="risk_revision",
            ),
        )
    else:
        reading_candidates = ()
        doc_candidates = ()
        doc_intel = DocumentIntelligenceResult(
            profile=document_analysis.ANNUAL_PLANNING,
            items=(),
        )

    instr_candidates = instruction_candidates(instruction)

    scope = ContextScope(
        candidates={
            RISK_METHODOLOGY_SOURCE_ID: meth_candidates,
            RISK_UNIVERSE_SOURCE_ID: unit_candidates,
            RISK_DRIVERS_SOURCE_ID: driver_candidates,
            RISK_DOCUMENT_READINGS_SOURCE_ID: reading_candidates,
            RISK_DOCUMENTS_SOURCE_ID: doc_candidates,
            RISK_INSTRUCTION_SOURCE_ID: instr_candidates,
        },
        selector_context={"instruction": str(instruction or "").strip()},
    )
    return scope, in_scope_units, doc_intel


def risk_universe_scope(
    workspace: Workspace,
    *,
    year: int,
    instruction: str,
    document_ids: Iterable[str] = (),
) -> tuple[ContextScope, list[dict]]:
    """Build the ``risk.universe`` context scope and return ``(scope, in_scope_units)``."""
    scope, in_scope_units, _ = risk_universe_scope_with_intelligence(
        workspace,
        year=year,
        instruction=instruction,
        document_ids=document_ids,
    )
    return scope, in_scope_units


def omitted_units(
    in_scope_units: list[dict], manifest: ContextManifest
) -> list[dict]:
    """Units held by the assessment that the context budget did not supply (§5.3)."""
    supplied_ids = {
        sel.source_ref.split(":", 1)[1]
        for sel in manifest.selections
        if sel.source_id == RISK_UNIVERSE_SOURCE_ID and sel.source_ref.startswith("unit:")
    }
    return [
        {"unit_id": u["id"], "name": u["name"], "business_group": u.get("business_group") or ""}
        for u in in_scope_units
        if u["id"] not in supplied_ids
    ]
