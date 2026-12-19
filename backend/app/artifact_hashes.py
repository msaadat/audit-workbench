"""Material artifact projections and the parent hashes computed from them.

One artifact ref, one identity. Executors guard their commits on these hashes,
receipts prove their postconditions with them, and capability readiness asks
whether an artifact's stamped parents still hash to the same thing — which only
agrees by construction because all three call the same projection.

It lives apart from :mod:`workspace_transactions` for exactly that reason: the
hashes are a read-only reading of the workspace, and the layers that may not
touch the transaction subsystem — the declarative capability layer above all —
must still be able to ask what an artifact hashes to today. Nothing here
writes, locks, or journals.
"""

from __future__ import annotations

import hashlib
import json
import re

from . import artifact_kinds
from .workspaces import Workspace, WorkspaceError


def canonical_sha1(value: object) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha1(encoded.encode("utf-8")).hexdigest()


#: Keys that say when or by whom, never what. ``provenance`` is the file
#: model's stamp (who produced the artifact, from which inputs): stamping it is
#: an annotation about the artifact, and hashing it would make re-stamping read
#: as the artifact changing — the same reason ``review_status`` is left out of
#: an RCM row's projection.
_VOLATILE_KEYS = frozenset(
    {"updated", "updated_at", "generated_at", "completed_at", "provenance"}
)


def material_projection(value: object) -> object:
    """Remove volatile timestamps and provenance stamps before hashing."""
    if isinstance(value, dict):
        return {
            key: material_projection(item)
            for key, item in value.items()
            if key not in _VOLATILE_KEYS
        }
    if isinstance(value, list):
        return [material_projection(item) for item in value]
    return value


# ``review_status`` is deliberately absent. Sign-off is an annotation the
# auditor makes *about* a row, not part of what the row asserts, and hashing it
# made marking a row reviewed read as "the evidence changed" — conflicting an
# in-flight commit against that row and staling any finding anchored to it.
_RCM_MATERIAL_FIELDS = (
    "id", "process", "risk", "risk_rating", "business_cycle",
    "control_attributes", "control",
    "control_type", "control_owner", "criteria", "criteria_refs",
    "evidence_refs",
)


def rcm_material_projection(row: dict | None) -> dict | None:
    """Return the auditor-editable basis of an RCM row.

    Links to generated tests, execution rollups, and finding links are derived
    workflow output.  They must not invalidate work that was generated from the
    row's risk-and-control definition.
    """
    if row is None:
        return None
    return {field: row.get(field) for field in _RCM_MATERIAL_FIELDS}


# A Data Test's marking is derived from its runs and its rulings, and is
# re-projected on every read. Hashing it would make reading a test change its
# own parent hash, and would let recording a disposition abort a run already in
# flight against the definition it was recorded on.
#
# ``redundancy``, ``result_summary`` and ``exception_count`` are written onto
# the record by reads too — the redundancy scan and the RCM roll-up both run
# inside readiness, so ``get_audit_progress`` set them on the steering loop's
# copy, and every ``run_data_test`` the loop then attempted conflicted with
# the unchanged file on disk.
_DATATEST_DERIVED_FIELDS = frozenset({
    "status",
    "evaluation",
    "exception_dispositions",
    "semantic_review",
    "conclusion_source",
    "control_conclusion_source",
    "control_conclusion_input_sha1",
    "control_conclusion_stale",
    "open_exception_count",
    "exception_count",
    "result_summary",
    "redundancy",
})


def datatest_material_projection(item: dict | None) -> dict | None:
    """Return the basis of a Data Test, without what its runs derived from it."""
    if item is None:
        return None
    return {
        key: value
        for key, value in item.items()
        if key not in _DATATEST_DERIVED_FIELDS
    }


def _unsupported(ref: str) -> WorkspaceError:
    return WorkspaceError(f"Unsupported parent reference '{ref}'.")


def _planning(workspace: Workspace, item_id: str, ref: str) -> object:
    if item_id == "context":
        return workspace.planning.get("context") or {}
    if item_id == "apm":
        return {
            "markdown": workspace.planning.get("apm_markdown") or "",
            "created_by": workspace.planning.get("created_by"),
            "updated": workspace.planning.get("updated"),
        }
    if item_id == "cycle" or item_id.startswith("cycle."):
        # The shape a matrix row's ``process`` and the ruleset's roles are
        # chosen from — what the artifact asserts, without who wrote it or
        # when. A cycle reshaped under an in-flight matrix must conflict
        # that commit; an auditor re-saving the same steps must not.
        # ``cycle.<MTX-id>`` is another matrix's (framework 4f).
        from . import rcm_files

        cycle = rcm_files.cycle(workspace, item_id.partition(".")[2])
        return material_projection(
            {
                key: cycle.get(key)
                for key in ("name", "steps", "cross_cutting")
            }
            if cycle
            else None
        )
    raise _unsupported(ref)


# Data-workbench artifacts. The exploratory analysis workflow guards its
# commits on the tables it read, the joins it materialized, and the analysis
# definitions it executed, so those need material parent projections too.
# A table's projection is its durable entry plus the loader signature, so a
# replaced or re-imported source is a parent change rather than a silent
# basis swap.
def _table(workspace: Workspace, item_id: str, ref: str) -> object:
    entry = next(
        (item for item in workspace.tables if item.get("name") == item_id), None
    )
    if entry is None:
        return None
    try:
        signature = list(workspace._table_signature(item_id))
    except Exception as error:
        signature = [type(error).__name__, str(error)]
    return material_projection({"table": entry, "signature": signature})


def _join(workspace: Workspace, item_id: str, ref: str) -> object:
    return material_projection(
        next((item for item in workspace.joins if item.get("name") == item_id), None)
    )


def _analysis(workspace: Workspace, item_id: str, ref: str) -> object:
    return material_projection(
        next((item for item in workspace.analyses if item.get("id") == item_id), None)
    )


def _rcm(workspace: Workspace, item_id: str, ref: str) -> object:
    return rcm_material_projection(
        next((item for item in workspace.rcm if item.get("id") == item_id), None)
    )


def _document(workspace: Workspace, item_id: str, ref: str) -> object:
    # The document-analysis workflow guards its commits on the document
    # entry, so a replaced source or a re-extraction is a parent change
    # rather than a silent basis swap under a running analysis.
    return material_projection(
        next((item for item in workspace.documents if item.get("id") == item_id), None)
    )


def _document_analysis(workspace: Workspace, item_id: str, ref: str) -> object:
    # A generated analysis lives in its own sidecar, so the postcondition a
    # receipt proves is that sidecar's material content, not a workspace
    # collection entry. The import is local because ``document_analysis``
    # depends on ``workspaces`` rather than the other way round.
    from .document_analysis import effective_analysis_projection, generated_projection

    if item_id.endswith(":effective"):
        doc_id = item_id[: -len(":effective")]
        return material_projection(effective_analysis_projection(workspace, doc_id))
    return material_projection(generated_projection(workspace, item_id))


def _requirement_register(workspace: Workspace, item_id: str, ref: str) -> object:
    from . import requirement_registers

    record = requirement_registers.find(workspace, item_id)
    return material_projection(requirement_registers.material(record)) if record else None


def _datatest(workspace: Workspace, item_id: str, ref: str) -> object:
    return datatest_material_projection(
        next((item for item in workspace.data_tests if item.get("id") == item_id), None)
    )


def _doctest(workspace: Workspace, item_id: str, ref: str) -> object:
    # Document tests live in their own sidecars, so the projection is the
    # summary the workspace itself indexes; the import is local because
    # ``doc_tests`` depends on this module for its linked writes.
    from .doc_tests import list_tests

    return next(
        (item for item in list_tests(workspace) if item.get("id") == item_id),
        None,
    )


def _observation(workspace: Workspace, item_id: str, ref: str) -> object:
    return next((item for item in workspace.observations if item.get("id") == item_id), None)


def _finding(workspace: Workspace, item_id: str, ref: str) -> object:
    return next((item for item in workspace.findings if item.get("id") == item_id), None)


def _report(workspace: Workspace, item_id: str, ref: str) -> object:
    if item_id not in artifact_kinds.get("report").fixed_ids:
        raise _unsupported(ref)
    return workspace.report


def _analysis_summary(workspace: Workspace, item_id: str, ref: str) -> object:
    # One EDA memo per scope of tables; ``current`` is the engagement-wide one,
    # and a memo not yet written hashes as empty, so a run can guard on the
    # memo it is about to write. The material projection deliberately excludes
    # the generation stamp: what makes a memo the same memo is its prose and
    # the result basis it was written against, not which run produced it.
    from . import analysis_memos

    if not re.fullmatch(r"[A-Za-z0-9_-]+", str(item_id)):
        raise _unsupported(ref)
    summary = analysis_memos.get(workspace, item_id) or {}
    return material_projection(
        {
            "markdown": summary.get("markdown") or "",
            "basis_sha1": summary.get("basis_sha1") or "",
        }
    )


def _procedure(workspace: Workspace, item_id: str, ref: str) -> object:
    return material_projection(
        next((item for item in workspace.work_program if item.get("id") == item_id), None)
    )


def _cycle_ruleset(workspace: Workspace, item_id: str, ref: str) -> object:
    # The rules an auditor approves, not their measurement against the corpus
    # nor the approval itself — the ruleset's own hash rule, reused.
    from . import cycle_rulesets

    record = cycle_rulesets.load(workspace, item_id)
    return cycle_rulesets.definition_of(record) if record is not None else None


def _doctest_item(workspace: Workspace, item_id: str, ref: str) -> object:
    from . import doc_tests

    test_id, _, child_id = item_id.partition(":")
    if not child_id or not doc_tests.exists(workspace, test_id):
        return None
    test = doc_tests.load_test(workspace, test_id)
    return material_projection(
        next((item for item in test.get("items") or [] if item.get("id") == child_id), None)
    )


def _consolidation(workspace: Workspace, item_id: str, ref: str) -> object:
    # A suggestion exists only against the exceptions it was made for, so an
    # outgrown group projects as absent — which is what it is.
    from . import finding_consolidation

    return material_projection(
        next(
            (
                item for item in finding_consolidation.current_groups(workspace)
                if item.get("group_id") == item_id
            ),
            None,
        )
    )


def _working_paper(workspace: Workspace, item_id: str, ref: str) -> object:
    from . import working_papers

    return material_projection(working_papers.stored_rcm_paper(workspace, item_id))


def _ruleset(workspace: Workspace, item_id: str, ref: str) -> object:
    return material_projection(
        next((item for item in workspace.rulesets if item.get("id") == item_id), None)
    )


def _document_schema(workspace: Workspace, item_id: str, ref: str) -> object:
    # The vocabulary a reading is stamped with: its fields and their hash,
    # not when it was induced.
    from . import document_schemas

    return material_projection(document_schemas.load_schema(workspace, item_id))


def _evidence_request(workspace: Workspace, item_id: str, ref: str) -> object:
    return material_projection(
        next(
            (item for item in workspace.evidence_requests if item.get("id") == item_id),
            None,
        )
    )


def _template(workspace: Workspace, item_id: str, ref: str) -> object:
    from . import templates_store

    try:
        return {"markdown": templates_store.get_template(workspace, item_id).get("markdown")}
    except (WorkspaceError, KeyError, ValueError):
        return None


def _knowledge_pack(workspace: Workspace, item_id: str, ref: str) -> object:
    # ``<scope>/<pack id>``, since a pack lives in the workspace or in its
    # owner's home and the same id may name one in each.
    from . import methodology

    scope, _, pack_id = item_id.partition("/")
    try:
        pack = methodology.get_pack(workspace, scope, pack_id)
    except (WorkspaceError, KeyError, ValueError):
        return None
    return material_projection(
        {key: value for key, value in pack.items() if key not in {"created", "saved_at"}}
    )


def _skill(workspace: Workspace, item_id: str, ref: str) -> object:
    # A skill is what its files say; its version hash is exactly that.
    from . import skills

    try:
        return {"version": skills.load_skill(workspace, item_id)["version"]}
    except WorkspaceError:
        return None


_FILE_PLACEMENT = frozenset({"sign_off", "folder", "path"})


def _file(workspace: Workspace, item_id: str, ref: str) -> object:
    # A projected file (``rcm.default``) is what its members are: their own
    # hashes, so the file moves exactly when one of its records does.
    from . import engagement_files

    if engagement_files.is_projected_id(item_id):
        members = engagement_files.members(workspace, item_id)
        return parent_hashes(workspace, members) if members else None
    record = next((item for item in workspace.files if item.get("id") == item_id), None)
    # A sign-off is a person's annotation about the file, as ``review_status``
    # is about an RCM row: signing off must not read as the file changing.
    # Nor does filing it in another folder: where it is kept is not what it says.
    return material_projection(
        {key: value for key, value in record.items() if key not in _FILE_PLACEMENT}
        if record is not None
        else None
    )


def _audit_plan(workspace: Workspace, item_id: str, ref: str) -> object:
    plan_root = workspace.root / "Plan"
    if item_id == "methodology":
        path = plan_root / "methodology.json"
    elif item_id.startswith("assessment."):
        year = item_id.split(".", 1)[1]
        if not year.isdigit():
            raise _unsupported(ref)
        path = plan_root / "assessments" / year / "assessment.json"
    else:
        raise _unsupported(ref)
    if not path.is_file():
        return None
    try:
        return material_projection(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, json.JSONDecodeError):
        return None


#: The material projection of every registered kind, keyed by the kind's
#: registered name. A test holds the two tables equal: a kind cannot be
#: declared without saying what it hashes to.
_PROJECTORS = {
    "planning": _planning,
    "table": _table,
    "join": _join,
    "analysis": _analysis,
    "rcm": _rcm,
    "document": _document,
    "document_analysis": _document_analysis,
    "requirement_register": _requirement_register,
    "datatest": _datatest,
    "doctest": _doctest,
    "observation": _observation,
    "finding": _finding,
    "report": _report,
    "analysis_summary": _analysis_summary,
    "procedure": _procedure,
    "cycle_ruleset": _cycle_ruleset,
    "doctest_item": _doctest_item,
    "consolidation": _consolidation,
    "working_paper": _working_paper,
    "ruleset": _ruleset,
    "document_schema": _document_schema,
    "evidence_request": _evidence_request,
    "template": _template,
    "knowledge_pack": _knowledge_pack,
    "skill": _skill,
    "file": _file,
    "audit_plan": _audit_plan,
}


_unregistered = sorted(set(_PROJECTORS) - set(artifact_kinds.KIND_BY_NAME))
if _unregistered:
    raise RuntimeError(f"Projections name unregistered kinds: {', '.join(_unregistered)}.")


def projectable_kinds() -> frozenset[str]:
    """The kinds an artifact may be stamped against as a parent today."""

    return frozenset(_PROJECTORS)


def artifact_projection(workspace: Workspace, ref: str) -> object:
    kind, separator, item_id = str(ref).partition(":")
    if not separator:
        raise WorkspaceError(f"Invalid parent reference '{ref}'.")
    if not artifact_kinds.is_registered(kind):
        raise WorkspaceError(
            f"Unsupported parent reference '{ref}': '{kind}' is not an artifact kind."
        )
    projector = _PROJECTORS.get(kind)
    if projector is None:
        raise _unsupported(ref)
    return projector(workspace, item_id, ref)


def parent_hashes(workspace: Workspace, refs: list[str] | tuple[str, ...]) -> dict[str, str]:
    return {
        ref: canonical_sha1(material_projection(artifact_projection(workspace, ref)))
        for ref in refs
    }
