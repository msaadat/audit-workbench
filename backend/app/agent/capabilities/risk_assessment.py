"""The ``risk.revised`` capability: one bounded model revision of a yearly risk
assessment from an auditor's free-form instruction (§5.2–5.3).
"""

from __future__ import annotations

from dataclasses import dataclass

from ...artifact_hashes import parent_hashes
from ...audit_plan import store as plan_store
from ...workspaces import AUDIT_PLAN_WORKSPACE_KIND, Workspace, WorkspaceError
from ..workflow import Capability, Readiness, UnitSpec, canonical_sha1
from ..workflows import risk_assessment as risk_workflow

CAPABILITY_IDS: tuple[str, ...] = ("risk.revised",)

RISK_CONTEXT = {"risk_revision": "risk.universe"}


@dataclass(frozen=True)
class RiskRevisionRequest:
    """Resolved request for one risk-assessment revision turn."""

    year: int
    instruction: str
    document_ids: tuple[str, ...]
    run_key: str

    @property
    def unit_id(self) -> str:
        return f"risk:{self.year}:{self.run_key[:12]}"

    @property
    def assessment_ref(self) -> str:
        return f"audit_plan:assessment.{self.year}"

    @property
    def parent_refs(self) -> tuple[str, ...]:
        refs: list[str] = [self.assessment_ref]
        for doc_id in self.document_ids:
            refs.append(f"document:{doc_id}")
            refs.append(f"document_analysis:{doc_id}:effective")
        return tuple(refs)


def resolve_revision_request(workspace: Workspace, scope: dict) -> RiskRevisionRequest:
    """Validate and resolve the scope for a ``risk.revised`` run."""
    if getattr(workspace, "kind", "audit") != AUDIT_PLAN_WORKSPACE_KIND:
        raise WorkspaceError("Risk assessment revisions only run inside audit_plan workspaces.")

    instruction = str(
        scope.get("instruction") or scope.get("text") or ""
    ).strip()
    if not instruction:
        raise WorkspaceError("Provide an instruction describing what changed this year.")

    year_raw = scope.get("year")
    if year_raw is None:
        for ref in scope.get("target_refs") or []:
            text = str(ref or "")
            if text.startswith("audit_plan:assessment."):
                year_raw = text.split("audit_plan:assessment.", 1)[1]
                break
    if year_raw is None:
        years = plan_store.list_years(workspace)
        if not years:
            raise WorkspaceError("Create an assessment year before running a revision.")
        year_raw = years[0]

    year = plan_store._validate_year(year_raw)
    raw = plan_store._load_raw(workspace, year)
    if raw.get("locked"):
        raise WorkspaceError(
            f"Assessment {year} is locked; unlock it before proposing score revisions."
        )
    if not any(u.get("in_scope", True) for u in raw.get("units") or []):
        raise WorkspaceError(f"Assessment {year} has no in-scope units to evaluate.")

    doc_ids: list[str] = []
    known_docs = {str(d.get("id")) for d in workspace.documents}
    for doc_id in scope.get("document_ids") or []:
        cid = str(doc_id or "").strip()
        if cid:
            if cid not in known_docs:
                raise WorkspaceError(f"Attached document '{cid}' not found in workspace.")
            if cid not in doc_ids:
                doc_ids.append(cid)
    for ref in scope.get("target_refs") or []:
        text = str(ref or "")
        if text.startswith("document:"):
            cid = text.split(":", 1)[1].strip()
            if cid:
                if cid not in known_docs:
                    raise WorkspaceError(f"Attached document '{cid}' not found in workspace.")
                if cid not in doc_ids:
                    doc_ids.append(cid)

    refs = [
        f"audit_plan:assessment.{year}",
        *(
            ref
            for d in doc_ids
            for ref in (f"document:{d}", f"document_analysis:{d}:effective")
        ),
    ]
    hashes = parent_hashes(workspace, refs)
    run_key = canonical_sha1({
        "year": year,
        "instruction": instruction,
        "documents": doc_ids,
        "parents": hashes,
    })
    return RiskRevisionRequest(
        year=year,
        instruction=instruction,
        document_ids=tuple(doc_ids),
        run_key=run_key,
    )


def _revised_ready(workspace: Workspace, scope: dict) -> Readiness:
    try:
        req = resolve_revision_request(workspace, scope)
    except WorkspaceError as error:
        return Readiness("blocked", (str(error),))
    return Readiness(
        "missing",
        (f"revision for {req.year} has not been proposed yet",),
        details={"year": req.year, "documents": len(req.document_ids)},
    )


def _revised_units(workspace: Workspace, scope: dict) -> list[UnitSpec]:
    try:
        req = resolve_revision_request(workspace, scope)
    except WorkspaceError:
        return []
    return [
        UnitSpec(
            req.unit_id,
            "risk_revision",
            f"Propose {req.year} risk assessment changes",
            req.parent_refs,
            {
                "year": req.year,
                "instruction": req.instruction,
                "document_ids": list(req.document_ids),
                "run_key": req.run_key,
            },
        )
    ]


def _risk_revised() -> Capability:
    return Capability(
        "risk.revised",
        "risk_revision",
        "Risk assessment revision",
        "audit_plan",
        risk_workflow.dependencies("risk.revised"),
        _revised_ready,
        _revised_units,
        context=RISK_CONTEXT,
        produces=("audit_plan",),
        accepts_refs=("audit_plan", "document"),
    )


def capabilities() -> tuple[Capability, ...]:
    return (_risk_revised(),)


__all__ = [
    "CAPABILITY_IDS",
    "RISK_CONTEXT",
    "RiskRevisionRequest",
    "capabilities",
    "resolve_revision_request",
]
