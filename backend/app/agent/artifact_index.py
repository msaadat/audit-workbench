"""Engagement artifact index and deterministic target resolver."""

from __future__ import annotations

import hashlib
import json
import re
from difflib import SequenceMatcher

from .. import (
    analysis_memos,
    projection_cache,
    artifact_kinds,
    artifact_provenance,
    criteria,
    cycle_rulesets,
    doc_tests,
    requirement_registers,
    document_schemas,
    engagement_files,
    finding_consolidation,
    free_files,
    report,
    skills,
    working_papers,
)
from ..workspaces import Workspace

STRONG_SCORE = 0.86
WEAK_SCORE = 0.54
TIE_MARGIN = 0.08


def canonical_sha1(value: object) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha1(encoded.encode("utf-8")).hexdigest()


def _tokens(value: object) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", str(value or "").casefold()))


def _entry(
    kind: str, item_id: str, primary: str, item: dict, *, body: str = "", linked=None, status=None,
) -> dict:
    # Every listed kind is a registered one: the registry is what says what a
    # kind is, so an index entry of a kind it does not know is a kind nothing
    # else — the folder, the hashes, the viewers — knows how to treat.
    artifact_kinds.get(kind)
    ref = f"{kind}:{item_id}"
    sha1 = canonical_sha1(item)
    return {
        "ref": ref, "kind": kind, "id": item_id,
        "title": str(primary or ""),
        "status": item.get("status") if status is None else status,
        "created_by": item.get("created_by"),
        "agent_run_id": item.get("agent_run_id"), "semantic_id": item.get("semantic_id"),
        "updated": item.get("updated") or item.get("created"),
        "sha1": sha1, "linked_refs": list(linked or []),
        # Read from the fields the record already carries (file model 1b);
        # the compact listing leaves it out, get_artifact returns it whole.
        "provenance": artifact_provenance.provenance(kind, item, revision=sha1),
        "search_primary": str(primary or "").casefold(),
        "search_body": str(body or "").casefold(),
    }


def build(workspace: Workspace) -> dict:
    """The engagement's artifact index: every entry, its hash and provenance.

    Kept between calls while nothing it reads has changed (framework 4a′).
    Most of its cost is Document Test hydration, which reads schemas,
    readings and rulesets written outside the revision, so the key is not the
    revision but ``projection_cache``'s signature of every file under the
    workspace, and of the auditor's reusable skills — the one thing listed
    from outside it. An index drawn for the workspace on disk stands in for
    ``workspace`` only when that instance is unchanged since it was loaded or
    saved and at the revision the index was drawn at; otherwise it is drawn
    from the instance, unsaved changes and all.

    The entries are shared with later callers: read them, never change them.
    """
    if workspace.has_unsaved_changes():
        return _build(workspace)
    try:
        reusable = skills.reusable_root(workspace)
    except Exception:
        # A workspace outside the registry's layout has no home to sign.
        return _build(workspace)
    root = workspace.root

    def draw() -> tuple[int, dict]:
        fresh = Workspace(root)
        return fresh.revision, _build(fresh)

    revision, index = projection_cache.cached(
        root, "artifact_index", draw, also=(reusable,)
    )
    if revision != workspace.revision:
        return _build(workspace)
    return {"revision": index["revision"], "entries": list(index["entries"])}


def _build(workspace: Workspace) -> dict:
    entries: list[dict] = []
    planning = workspace.planning
    entries.append(_entry("planning", "apm", "Audit planning memorandum", planning,
                          body=" ".join((planning.get("context") or {}).values()) if all(isinstance(v, str) for v in (planning.get("context") or {}).values()) else ""))
    from .. import rcm_files

    matrix_titles = {record["id"]: record.get("title") for record in workspace.rcm_files}
    for item in workspace.rcm:
        entries.append(_entry("rcm", item["id"], item.get("risk") or item.get("process") or item["id"], item,
                              body=" ".join(str(item.get(k) or "") for k in ("process", "control", "criteria")),
                              linked=list(item.get("test_refs") or [])))
        # The matrix the row is in (framework 4f): its file is rcm.<matrix>.
        matrix = rcm_files.instance_of(item)
        if matrix != rcm_files.DEFAULT:
            entries[-1]["file_instance"] = matrix
            entries[-1]["file_title"] = str(matrix_titles.get(matrix) or matrix)
    for item in workspace.work_program:
        entries.append(_entry("procedure", item["id"], item.get("objective") or item["id"], item,
                              body=" ".join(str(item.get(k) or "") for k in ("criteria", "method", "expected_evidence")),
                              linked=[f"rcm:{value}" for value in item.get("rcm_refs") or []]))
    for summary in doc_tests.list_tests(workspace):
        test = doc_tests.load_test(workspace, summary["id"])
        entries.append(_entry("doctest", test["id"], test.get("title") or test["id"], test,
                              body=str(test.get("kind") or ""), linked=[
                                  *[f"procedure:{v}" for v in test.get("procedure_refs") or []],
                                  *([criteria.test_criterion(test)] if criteria.test_criterion(test) else []),
                              ]))
        for item in test.get("items") or []:
            item_id = f"{test['id']}:{item['id']}"
            entries.append(_entry("doctest_item", item_id, item.get("label") or item["id"], item,
                                  body=" ".join(str(item.get(k) or "") for k in ("question", "summary", "auditor_note")),
                                  linked=[f"doctest:{test['id']}"]))
    for item in workspace.findings:
        entries.append(_entry("finding", item["id"], item.get("title") or item["id"], item,
                              body=str(item.get("narrative") or ""),
                              status=finding_status(item),
                              linked=[
                                  *criteria.finding_refs(item),
                                  *[str(v) for v in item.get("test_refs") or []],
                                  *[f"procedure:{v}" for v in item.get("procedure_refs") or []],
                                  *[str(v) for v in item.get("execution_refs") or []],
                              ]))
    if workspace.report:
        hydrated = report.hydrate(workspace)
        entries.append(_entry("report", "working", "Audit report working content", hydrated))
    for item in workspace.analyses:
        entries.append(_entry("analysis", item["id"], item.get("title") or item["id"], item, body=str(item.get("note") or ""), linked=[f"table:{item['table']}"] if item.get("table") else []))
    for item in workspace.rulesets:
        entries.append(_entry("ruleset", item["id"], item.get("title") or item["id"], item, body=str(item.get("note") or ""), linked=[f"table:{item['table']}"]))
    for item in workspace.documents:
        entries.append(_entry("document", item["id"], item.get("title") or item.get("filename") or item["id"], item, body=str(item.get("category") or "")))
    for item in workspace.data_tests:
        entries.append(_entry(
            "datatest", item["id"], item.get("title") or item["id"], item,
            body=" ".join(str(item.get(k) or "") for k in ("objective", "engine", "status")),
            linked=[criteria.test_criterion(item)] if criteria.test_criterion(item) else [],
        ))
    for item in workspace.observations:
        entries.append(_entry(
            "observation", item["id"], item.get("summary") or item["id"], item,
            body=" ".join(str(item.get(k) or "") for k in ("outcome", "classification", "summary")),
            linked=[
                *([criteria.observation_ref(item)] if criteria.observation_ref(item) else []),
                str(item.get("execution_ref") or ""),
            ],
        ))
    # The suggested consolidations of the current exceptions, one artifact per
    # group: what the review proposed and what was decided. Without them a
    # reader could see a group once it was accepted — on the observations and
    # the finding it produced — but never the suggestions still waiting.
    for group in finding_consolidation.current_groups(workspace):
        entries.append(_entry(
            "consolidation", group["group_id"],
            group.get("proposed_title") or group["group_id"],
            consolidation_record(group),
            body=" ".join(
                str(group.get(key) or "")
                for key in ("relation", "root_cause_hypothesis", "rationale")
            ),
            linked=[
                *[f"observation:{value}" for value in group.get("observation_ids") or []],
                *[
                    f"finding:{member['finding_id']}"
                    for member in group.get("members") or []
                    if member.get("finding_id")
                ],
            ],
        ))
    for name in workspace.table_names():
        source = next((v for v in [*workspace.tables, *workspace.joins] if v.get("name") == name), {"name": name})
        entries.append(_entry("table", name, name, source))
    # Kinds the index did not list before the kind registry (file model step
    # 1a). They come last so an unfiltered listing cut by its limit loses them
    # before it loses anything a reader already relied on; ``kind_counts``
    # still totals them.
    for record in cycle_rulesets.list_rulesets(workspace):
        ruleset_id = str(record.get("ruleset_id") or "")
        if not ruleset_id:
            continue
        # The matrix whose cycle the rules link (framework 4f).
        matrix = cycle_rulesets.matrix_of(record)
        entries.append(_entry(
            "cycle_ruleset", ruleset_id,
            f"Cycle ruleset — {record.get('cycle_label') or ruleset_id}", record,
            linked=[rcm_files.cycle_ref(matrix)],
        ))
        if matrix != rcm_files.DEFAULT:
            entries[-1]["file_instance"] = matrix
            entries[-1]["file_title"] = str(matrix_titles.get(matrix) or matrix)
    for record in document_schemas.list_schemas(workspace):
        document_type = str(record.get("document_type") or "")
        if not document_type:
            continue
        entries.append(_entry(
            "document_schema", document_type,
            f"Document schema — {document_type}", record,
            body=" ".join(
                str(field.get("label") or field.get("name") or "")
                for field in record.get("fields") or []
                if isinstance(field, dict)
            ),
            status=f"version {record.get('schema_version')}" if record.get("schema_version") else None,
        ))
    for row in workspace.rcm:
        rcm_id = str(row.get("id") or "")
        paper = working_papers.stored_rcm_paper(workspace, rcm_id) if rcm_id else None
        if paper is None:
            continue
        entries.append(_entry(
            "working_paper", rcm_id, f"Working paper — {rcm_id}",
            {**paper, "updated": paper.get("generated_at")}, linked=[f"rcm:{rcm_id}"],
        ))
    for memo in analysis_memos.memos(workspace):
        entries.append(_entry(
            "analysis_summary", str(memo["id"]), str(memo.get("title") or "EDA memo"),
            {**memo, "updated": memo.get("generated_at")},
            body=", ".join(memo.get("tables") or ()) or "every table",
            status="written" if str(memo.get("markdown") or "").strip() else "empty",
        ))
    for meta in skills.list_skills(workspace):
        entries.append(_entry(
            "skill", meta["name"], meta["name"], meta,
            body=str(meta.get("description") or ""),
            # Leads with the acceptance, as a file leads with its sign-off, so
            # ``statuses: ["draft"]`` lists what awaits the auditor.
            status=f"{meta.get('status') or 'accepted'} · {meta.get('mode')} · {meta.get('scope')}",
        ))
    for item in workspace.files:
        # The status leads with the review state, so ``statuses: ["draft"]``
        # narrows a listing to the files no person has signed off.
        text = item.get("content") if item.get("content_type") in free_files.TEXT_TYPES else ""
        entries.append(_entry(
            "file", item["id"], str(item.get("title") or item["id"]), item,
            body=" ".join((str(item.get("output_kind") or ""), str(text or "")[:4000])),
            status=(
                f"{free_files.review_state(item)['state']} · "
                f"{item.get('output_kind') or 'generic'}"
            ),
            linked=[
                *([f"skill:{(item.get('skill') or {}).get('name')}"] if item.get("skill") else []),
                *[str(ref) for ref in item.get("input_refs") or []],
            ],
        ))
    for register in requirement_registers.registers(workspace):
        listed = requirement_registers.summary(register)
        entries.append(_entry(
            "requirement_register", str(register["id"]),
            str(register.get("title") or register["id"]), register,
            body=str(register.get("description") or ""),
            status=f"{listed['answered']} of {listed['items']} answered",
        ))
    for item in workspace.evidence_requests:
        entries.append(_entry(
            "evidence_request", item["id"],
            str(item.get("reason") or item.get("next_action") or item["id"]), item,
            body=" ".join(
                str(value) for value in item.get("missing_document_types") or []
            ),
            linked=[
                *([f"rcm:{item['rcm_id']}"] if item.get("rcm_id") else []),
                *([f"doctest:{item['document_test_id']}"] if item.get("document_test_id") else []),
            ],
        ))
    # The engagement's files (framework 4a), projected over the entries above:
    # the memorandum, the matrix, the findings register, each document and
    # table. Listed last, as ``file`` entries beside the native free files, so
    # ``file:<id>`` reaches any file through the one index.
    for file in engagement_files.project(workspace, entries):
        entry = _entry(
            "file", file["id"], file["title"], file,
            status=f"{file['mode']} · {file['member_count']} record{'s' if file['member_count'] != 1 else ''}",
        )
        entry["file"] = file
        entries.append(entry)
    revision = canonical_sha1([{k: item.get(k) for k in ("ref", "sha1")} for item in entries])
    return {"revision": f"sha1:{revision}", "entries": entries}


def finding_status(item: dict) -> str:
    """A finding's standing as a listing shows it.

    Findings carry no ``status`` field, so a listing showed none, and an
    absorbed finding looked exactly like the lead that reports it. An agent
    reading such a list took five absorbed findings for duplicates and deleted
    them; the role is stated here so the list itself says what each one is.
    """
    consolidation = item.get("consolidation") or {}
    if finding_consolidation.is_absorbed(item):
        return f"absorbed into {consolidation.get('into')} (kept; reported under it)"
    if finding_consolidation.is_lead(item):
        return "consolidated lead"
    return "confirmed" if item.get("auditor_confirmed") else "draft"


def consolidation_record(group: dict) -> dict:
    """One suggested group as a reader sees it: the group, its members, and
    its decision as a ``status`` — ``undecided`` until someone answers."""
    return {**group, "status": str(group.get("decision") or "undecided")}


def compact(index: dict) -> dict:
    return {
        "revision": index["revision"],
        "artifacts": [
            {k: item.get(k) for k in ("id", "ref", "kind", "title", "status", "created_by", "semantic_id", "updated", "linked_refs")}
            for item in index["entries"]
        ],
    }


def canonical_id(value: object, kind: str) -> str:
    """Return the durable id from either a bare id or a typed artifact ref.

    Model-facing indexes expose both forms, but action arguments persist bare
    ids.  Reject a typed ref for the wrong artifact kind instead of silently
    accepting a cross-kind relationship.
    """
    text = str(value or "").strip()
    if not text:
        return ""
    prefix, separator, item_id = text.partition(":")
    if not separator:
        return text
    if prefix != kind:
        raise ValueError(
            f"Expected artifact kind '{kind}', not reference '{text}'."
        )
    if not item_id:
        raise ValueError(f"Artifact reference '{text}' has no durable id.")
    return item_id


def resolve(index: dict, kind: str, selector: str | None, resolved_id: str | None = None) -> dict:
    candidates = [item for item in index["entries"] if item["kind"] == kind]
    needle = str(resolved_id or selector or "").strip()
    exact_refs = {needle, f"{kind}:{needle}"}
    exact = next((item for item in candidates if item["ref"] in exact_refs or item["id"] == needle), None)
    if exact:
        return _resolution(index, exact, 1.0, "exact structured reference", [])
    normalized = " ".join(_tokens(needle))
    if not normalized:
        return _unresolved(index, [])
    exact_names = [item for item in candidates if " ".join(_tokens(item["search_primary"])) == normalized]
    if len(exact_names) == 1:
        return _resolution(index, exact_names[0], 0.98, "exact normalized title", [])
    if len(exact_names) > 1:
        return _unresolved(index, [
            {"ref": item["ref"], "id": item["id"], "title": item["title"], "score": 0.98, "reason": "exact normalized title", "sha1": item["sha1"]}
            for item in exact_names
        ], confidence=0.98, reason="multiple exact title matches")
    needle_tokens = _tokens(needle)
    ranked = []
    for item in candidates:
        primary_tokens = _tokens(item["search_primary"])
        body_tokens = _tokens(item["search_body"])
        primary_overlap = len(needle_tokens & primary_tokens) / max(1, len(needle_tokens))
        body_overlap = len(needle_tokens & body_tokens) / max(1, len(needle_tokens))
        fuzzy = SequenceMatcher(None, normalized, " ".join(_tokens(item["search_primary"]))).ratio()
        score = max(primary_overlap * 0.94, body_overlap * 0.72, fuzzy * 0.68)
        if score >= WEAK_SCORE:
            reason = "title token match" if primary_overlap >= body_overlap else "narrative token match"
            ranked.append((score, reason, item))
    ranked.sort(key=lambda value: (-value[0], value[2]["ref"]))
    display = [
        {"ref": item["ref"], "id": item["id"], "title": item["title"], "score": round(score, 3), "reason": reason, "sha1": item["sha1"]}
        for score, reason, item in ranked[:8]
    ]
    if not ranked:
        return _unresolved(index, display)
    top_score, reason, top = ranked[0]
    tied = len(ranked) > 1 and top_score - ranked[1][0] < TIE_MARGIN
    if top_score >= STRONG_SCORE and not tied:
        return _resolution(index, top, top_score, reason, display)
    return _unresolved(index, display, confidence=top_score, reason="weak or ambiguous match")


def by_ref(index: dict, ref: str) -> dict | None:
    return next((item for item in index["entries"] if item["ref"] == ref), None)


def _resolution(index: dict, item: dict, confidence: float, reason: str, candidates: list[dict]) -> dict:
    return {
        "index_revision": index["revision"], "resolved_id": item["id"],
        "resolved_ref": item["ref"], "confidence": round(confidence, 3),
        "reason": reason, "candidates": candidates, "sha1": item["sha1"],
        "title": item["title"], "created_by": item.get("created_by"),
    }


def _unresolved(index: dict, candidates: list[dict], confidence: float = 0.0, reason: str = "no match") -> dict:
    return {
        "index_revision": index["revision"], "resolved_id": None,
        "resolved_ref": None, "confidence": round(confidence, 3),
        "reason": reason, "candidates": candidates,
    }
