"""Typed command-action registry and domain-specific executors.

The registry is executable policy: persisted actions pin a definition version,
while only these local functions may mutate engagement artifacts.

**Catalog boundary (P11.2A).** The catalog holds target-specific operations:
CRUD, attachments, pins, manual edits, and the rerun of one identified existing
artifact. It may not generate or refresh an artifact family a registered
workflow outcome owns, because that would give one request two engines. The
generators removed for that reason, and the outcome that now owns each of
them, are:

===============================  ==================================
Removed action                   Owning workflow outcome
===============================  ==================================
``generate_apm``                 ``planning.apm_ready``
``infer_relationships``          ``data.relationships_inferred``
``run_document_test``            ``doc_tests.executed``
``rollup_rcm_results``           ``results.rolled_up``
``generate_all_rcm_working_papers``  ``working_papers.generated``
``generate_report``              ``report.working_draft``
``verify_audit_completion``      ``audit.verified``
===============================  ==================================

``run_document_test`` is the one removal that also closed a privacy and budget
hole: it called ``doc_tests.run_item`` with no model adapter, so a Q&A worklist
reached the provider outside the registered ``fieldwork.document_qa`` worker,
its declared page context, and the run's model budget.
"""

from __future__ import annotations

import copy
import uuid
from dataclasses import dataclass
from typing import Callable

from .. import (
    analytics,
    artifact_hashes,
    criteria,
    cycle_rulesets,
    cycle_vouching,
    data_tests,
    doc_tests,
    document_schemas,
    explore,
    finding_consolidation,
    findings,
    free_files,
    intake,
    artifact_provenance,
    markdown_artifacts,
    model_context,
    rcm_execution,
    rcm_files,
    report,
    requirement_registers,
    sandbox,
    validation,
    working_papers,
)
from .. import skills as skills_store
from ..field_names import resolve_columns
from ..workspaces import (
    JOIN_TYPES,
    Workspace, WorkspaceError, slugify,
)
from . import artifact_index

RISKS = {"read", "compute", "create", "reversible_mutation", "broad_rewrite", "destructive"}
MODEL_USAGES = {"none", "plan", "draft", "interpret_result"}
FAILURE_POLICIES = {"stop_dependents", "continue", "stop_run"}

Executor = Callable[[Workspace, dict, dict], dict]
Reconciler = Callable[[Workspace, dict], str]


@dataclass(frozen=True)
class ActionDefinition:
    type: str
    version: int
    description: str
    input_schema: dict
    output_schema: dict
    target_kinds: tuple[str, ...]
    risk: str
    model_usage: str
    failure_policy: str
    executor: Executor
    reconciler: Reconciler | None = None
    result_sanitizer: Callable[[dict], dict] = lambda value: value
    planning_significant: bool = False
    workspace_kinds: tuple[str, ...] = ("audit",)
    requires_approval: bool = True


class ActionRegistry:
    def __init__(self):
        self._definitions: dict[tuple[str, int], ActionDefinition] = {}

    def register(self, definition: ActionDefinition) -> None:
        key = (definition.type, definition.version)
        if key in self._definitions:
            raise RuntimeError(f"Duplicate action definition {definition.type}@{definition.version}.")
        if definition.risk not in RISKS or definition.model_usage not in MODEL_USAGES:
            raise RuntimeError(f"Invalid action policy on {definition.type}.")
        if definition.failure_policy not in FAILURE_POLICIES:
            raise RuntimeError(f"Invalid failure policy on {definition.type}.")
        if not isinstance(definition.input_schema, dict) or not isinstance(definition.output_schema, dict):
            raise RuntimeError(f"Action {definition.type} must declare schemas.")
        if definition.risk in {"create", "reversible_mutation", "broad_rewrite", "destructive"} and definition.reconciler is None:
            raise RuntimeError(f"Mutation action {definition.type} needs a reconciler.")
        self._definitions[key] = definition

    def get(self, type_: str, version: int = 1) -> ActionDefinition:
        try:
            return self._definitions[(type_, version)]
        except KeyError as error:
            if any(key[0] == type_ for key in self._definitions):
                raise WorkspaceError(f"Action '{type_}' version {version} is incompatible.") from error
            raise WorkspaceError(f"Unknown agent action '{type_}'.") from error

    def all(self) -> list[ActionDefinition]:
        return sorted(self._definitions.values(), key=lambda value: value.type)

    def for_workspace_kind(self, workspace_kind: str = "audit") -> list[ActionDefinition]:
        kind = str(workspace_kind or "audit")
        return sorted(
            (item for item in self._definitions.values() if kind in item.workspace_kinds),
            key=lambda value: value.type,
        )


REGISTRY = ActionRegistry()


def validate_schema(value: object, schema: dict, path: str = "args") -> None:
    """Small strict JSON-schema subset sufficient for persisted action args."""
    type_ = schema.get("type")
    expected = {
        "object": dict, "array": list, "string": str, "number": (int, float),
        "integer": int, "boolean": bool,
    }.get(type_)
    if expected and (not isinstance(value, expected) or type_ in {"number", "integer"} and isinstance(value, bool)):
        raise WorkspaceError(f"{path} must be {type_}.")
    if type_ == "object":
        properties = schema.get("properties") or {}
        required = schema.get("required") or []
        missing = [key for key in required if key not in value]
        if missing:
            raise WorkspaceError(f"{path}.{missing[0]} is required.")
        if schema.get("additionalProperties") is False:
            unknown = set(value) - set(properties)
            if unknown:
                raise WorkspaceError(f"Unknown {path} field '{sorted(unknown)[0]}'.")
        for key, item in value.items():
            if key in properties:
                validate_schema(item, properties[key], f"{path}.{key}")
    elif type_ == "array" and schema.get("items"):
        for index, item in enumerate(value):
            validate_schema(item, schema["items"], f"{path}[{index}]")
    if "enum" in schema and value not in schema["enum"]:
        raise WorkspaceError(f"{path} has an unsupported value.")


def validate_action(action: dict) -> ActionDefinition:
    definition = REGISTRY.get(str(action.get("type") or ""), int(action.get("definition_version") or 1))
    validate_schema(action.get("args") or {}, definition.input_schema)
    if definition.type == "create_custom_analysis":
        try:
            sandbox.validate(str(((action.get("args") or {}).get("spec") or {}).get("code") or ""))
        except sandbox.SandboxError as error:
            raise WorkspaceError(f"Invalid custom analysis code: {error}") from error
    elif definition.type == "edit_custom_analysis":
        spec = (((action.get("args") or {}).get("changes") or {}).get("spec"))
        if isinstance(spec, dict) and "code" in spec:
            try:
                sandbox.validate(str(spec.get("code") or ""))
            except sandbox.SandboxError as error:
                raise WorkspaceError(f"Invalid custom analysis code: {error}") from error
    elif definition.type == "create_document_test":
        _validate_document_test_action(action.get("args") or {})
    elif definition.type == "append_cycle_assertions":
        _validate_cycle_assertion_action(action.get("args") or {})
    target = action.get("target") or {}
    if definition.target_kinds and target.get("kind") not in definition.target_kinds:
        raise WorkspaceError(f"Action '{definition.type}' requires target kind: {', '.join(definition.target_kinds)}.")
    return definition


def _validate_cycle_assertion_action(args: dict) -> None:
    unknown = set(args) - {"expected_test_sha1", "assertions", "placement"}
    if unknown:
        raise WorkspaceError(
            f"Unknown append_cycle_assertions field '{sorted(unknown)[0]}'."
        )
    if not str(args.get("expected_test_sha1") or "").strip():
        raise WorkspaceError(
            "append_cycle_assertions requires expected_test_sha1."
        )
    assertions = args.get("assertions")
    if not isinstance(assertions, list) or not assertions:
        raise WorkspaceError("append_cycle_assertions requires typed assertions.")
    if len(assertions) > cycle_vouching.MAX_ASSERTIONS:
        raise WorkspaceError(
            f"append_cycle_assertions accepts at most {cycle_vouching.MAX_ASSERTIONS} assertions."
        )
    for index, assertion in enumerate(assertions):
        if not isinstance(assertion, dict):
            raise WorkspaceError(f"args.assertions[{index}] must be an object.")
        if not str(assertion.get("key") or "").strip():
            raise WorkspaceError(
                f"args.assertions[{index}].key is required for an agent mutation."
            )
    placement = args.get("placement")
    if placement is not None:
        if not isinstance(placement, dict):
            raise WorkspaceError("append_cycle_assertions placement must be an object.")
        unknown_placement = set(placement) - {"before_key", "after_key"}
        if unknown_placement:
            raise WorkspaceError(
                "Unknown append_cycle_assertions placement field "
                f"'{sorted(unknown_placement)[0]}'."
            )
        before = str(placement.get("before_key") or "").strip()
        after = str(placement.get("after_key") or "").strip()
        if bool(before) == bool(after):
            raise WorkspaceError(
                "append_cycle_assertions placement requires exactly one "
                "before_key or after_key."
            )


def _validate_document_test_action(args: dict) -> None:
    """Reject description-only document work before it enters the ledger."""
    kind = str(args.get("kind") or "")
    items = list(args.get("items") or [])
    # Convenience builders are allowed when they have enough source detail to
    # create substantive items themselves.
    if not items:
        if kind == "vouching" and str(args.get("table") or "").strip():
            return
        if kind == "review" and str(args.get("document_id") or "").strip():
            return
        if kind == "qa" and args.get("document_ids") and args.get("questions"):
            return
        raise WorkspaceError(
            f"A {kind or 'document'} test needs executable items or complete builder arguments."
        )
    for index, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            raise WorkspaceError(f"Document-test item {index} must be an object.")
        if kind == "vouching" and not item.get("checks"):
            raise WorkspaceError(f"Vouching item {index} needs comparison checks.")
        if kind == "attribute" and not item.get("attributes"):
            raise WorkspaceError(f"Attribute item {index} needs attributes.")
        if kind == "review" and not (
            item.get("page") not in (None, "")
            or str(item.get("excerpt") or "").strip()
            or str(item.get("summary") or "").strip()
        ):
            raise WorkspaceError(
                f"Review item {index} needs a page, excerpt, or review summary."
            )
        if kind == "qa" and not str(item.get("question") or "").strip():
            raise WorkspaceError(f"Q&A item {index} needs a question.")


def allocate_create_id(action: dict) -> None:
    args = action.setdefault("args", {})
    prefixes = {
        "create_rcm_row": "RCM-", "create_procedure": "PROC-", "create_finding": "F-",
        "draft_finding_from_observation": "F-",
        "create_document_test": "DT-",
        "create_data_test": "DAT-",
    }
    if not args.get("id") and action["type"] in prefixes:
        args["id"] = prefixes[action["type"]] + uuid.uuid4().hex[:6].upper()
    elif not args.get("id") and action["type"] == "create_requirement_register":
        args["id"] = requirement_registers.new_register_id()
    elif not args.get("id") and action["type"] == "create_rcm_matrix":
        args["id"] = rcm_files.new_matrix_id()
    elif not args.get("id") and action["type"] == "create_file":
        args["id"] = free_files.new_file_id()
    elif not args.get("id") and action["type"] == "draft_skill":
        # A skill is named by its own SKILL.md; one that names nothing fails
        # when it runs, with the validator's reason.
        try:
            front, _instructions = skills_store.parse_skill_md(str(args.get("skill_md") or ""))
            name = str(front.get("name") or "").strip()
        except WorkspaceError:
            name = ""
        if name:
            args["id"] = name
    elif not args.get("id") and action["type"] in {"create_validation_rules", "create_custom_analysis"}:
        args["id"] = uuid.uuid4().hex[:10]
    if action["type"] == "create_document_test":
        for item in args.get("items") or []:
            if isinstance(item, dict) and not item.get("id"):
                item["id"] = f"ITEM-{uuid.uuid4().hex[:8].upper()}"


CREATE_TARGET_KINDS = {
    "create_rcm_row": "rcm",
    "create_procedure": "procedure",
    "create_data_test": "datatest",
    "create_validation_rules": "ruleset",
    "create_custom_analysis": "analysis",
    "create_document_test": "doctest",
    "create_finding": "finding",
    "draft_finding_from_observation": "finding",
    "create_requirement_register": "requirement_register",
    "create_file": "file",
    "draft_skill": "skill",
}

# Some mutation actions write to a stable singleton rather than allocating an
# id in their arguments. The action catalog owns these domain-specific producer
# contracts; the ledger only asks the catalog to normalize references.
FIXED_ACTION_TARGETS = {
    "edit_report": ("report", "working"),
}


def normalize_created_targets(run: dict, created: list[dict]) -> list[dict]:
    """Resolve producer-action ids into durable artifact ids."""
    adjustments = []
    creators = {
        item["id"]: item
        for item in run.get("actions") or []
        if (
            item["type"] in FIXED_ACTION_TARGETS
            or (item["type"] in CREATE_TARGET_KINDS and item.get("args", {}).get("id"))
        )
    }
    argument_refs = {
        "rcm_id": "create_rcm_row",
    }
    for action in created:
        args = action.get("args") or {}
        for field, creator_type in argument_refs.items():
            reference = str(args.get(field) or "")
            creator = creators.get(reference)
            if creator is None or creator.get("type") != creator_type:
                continue
            durable_id = creator.get("args", {}).get("id")
            if durable_id:
                args[field] = durable_id
                if creator["id"] not in action["depends_on"]:
                    action["depends_on"].append(creator["id"])
                adjustments.append({
                    "action_id": action["id"], "kind": "argument_action_reference",
                    "field": field, "from": reference, "to": durable_id,
                })
    for action in created:
        target = action.get("target") or {}
        reference = str(target.get("resolved_id") or "")
        creator = creators.get(reference)
        if creator is not None:
            fixed_target = FIXED_ACTION_TARGETS.get(creator["type"])
            expected_kind = fixed_target[0] if fixed_target else CREATE_TARGET_KINDS[creator["type"]]
            definition = REGISTRY.get(action["type"], action["definition_version"])
            targets_doctest_item = definition.target_kinds == ("doctest_item",)
            if creator["type"] == "create_document_test" and targets_doctest_item:
                items = creator.get("args", {}).get("items") or []
                if len(items) != 1 or not isinstance(items[0], dict) or not items[0].get("id"):
                    raise WorkspaceError(
                        f"Action '{action['id']}' targets an item in create action '{creator['id']}', "
                        "which must define exactly one test item for that reference."
                    )
                target["kind"] = "doctest_item"
                target["resolved_id"] = f"{creator['args']['id']}:{items[0]['id']}"
            elif target.get("kind") != expected_kind:
                raise WorkspaceError(
                    f"Action '{action['id']}' target kind '{target.get('kind')}' cannot reference "
                    f"create action '{creator['id']}' ({expected_kind})."
                )
            else:
                target["resolved_id"] = fixed_target[1] if fixed_target else creator["args"]["id"]
            if creator["id"] not in action["depends_on"]:
                action["depends_on"].append(creator["id"])
            adjustments.append({
                "action_id": action["id"], "kind": "target_action_reference",
                "from": reference, "to": target["resolved_id"],
            })

        selector = str(target.get("selector") or "")
        if target.get("kind") != "doctest_item" or not selector.startswith("test_id:"):
            continue
        creator_id = selector.partition(":")[2]
        creator = creators.get(creator_id)
        if creator is None or creator["type"] != "create_document_test":
            continue
        items = creator.get("args", {}).get("items") or []
        if len(items) != 1 or not isinstance(items[0], dict) or not items[0].get("id"):
            raise WorkspaceError(
                f"Action '{action['id']}' targets an item in create action '{creator_id}', "
                "which must define exactly one test item for that reference."
            )
        target["selector"] = None
        target["resolved_id"] = f"{creator['args']['id']}:{items[0]['id']}"
        if creator_id not in action["depends_on"]:
            action["depends_on"].append(creator_id)
        adjustments.append({
            "action_id": action["id"], "kind": "target_action_reference",
            "from": selector, "to": target["resolved_id"],
        })
    return adjustments


def approval_required(definition: ActionDefinition, run: dict, action: dict) -> bool:
    if not definition.requires_approval:
        return False
    # Auto mode is an explicit authorization to execute every locally
    # validated action without an approval checkpoint. Permission mode keeps
    # approval gates for every mutation, including destructive actions and
    # broad rewrites.
    if run["mode"] == "auto":
        return False
    return definition.risk not in {"read", "compute"}


def artifact_snapshot(workspace: Workspace, kind: str, item_id: str) -> dict | None:
    if kind == "planning" and item_id == "apm":
        return copy.deepcopy(workspace.planning)
    collections = {
        "rcm": workspace.rcm, "procedure": workspace.work_program,
        "finding": workspace.findings, "analysis": workspace.analyses,
        "ruleset": workspace.rulesets,
        "document": workspace.documents, "datatest": workspace.data_tests,
        "observation": workspace.observations,
    }
    if kind in collections:
        return copy.deepcopy(next((item for item in collections[kind] if str(item.get("id")) == item_id), None))
    if kind == "doctest":
        return copy.deepcopy(doc_tests.load_test(workspace, item_id)) if doc_tests.exists(workspace, item_id) else None
    if kind == "doctest_item":
        test_id, _, child_id = item_id.partition(":")
        if not child_id or not doc_tests.exists(workspace, test_id):
            return None
        test = doc_tests.load_test(workspace, test_id)
        return copy.deepcopy(next((item for item in test.get("items") or [] if item.get("id") == child_id), None))
    if kind == "report" and item_id == "working":
        return copy.deepcopy(report.hydrate(workspace))
    if kind == "consolidation":
        group = next(
            (
                item for item in finding_consolidation.current_groups(workspace)
                if item.get("group_id") == item_id
            ),
            None,
        )
        return artifact_index.consolidation_record(group) if group is not None else None
    if kind == "table":
        return copy.deepcopy(next((item for item in [*workspace.tables, *workspace.joins] if item.get("name") == item_id), None))
    if kind == "evidence_request":
        return copy.deepcopy(next((item for item in workspace.evidence_requests if str(item.get("id")) == item_id), None))
    if kind == "cycle_ruleset":
        return cycle_rulesets.load(workspace, item_id)
    if kind == "document_schema":
        return document_schemas.load_schema(workspace, item_id)
    if kind == "working_paper":
        return working_papers.stored_rcm_paper(workspace, item_id)
    if kind == "requirement_register":
        return copy.deepcopy(requirement_registers.find(workspace, item_id))
    if kind == "rcm_matrix":
        return copy.deepcopy(rcm_files.find(workspace, item_id))
    if kind == "file":
        from .. import engagement_files

        if engagement_files.is_projected_id(item_id):
            try:
                return engagement_files.get_file(workspace, item_id)
            except WorkspaceError:
                return None
        return copy.deepcopy(next((item for item in workspace.files if str(item.get("id")) == item_id), None))
    if kind == "skill":
        from .. import skills

        try:
            definition = skills.load_skill(workspace, item_id)
        except WorkspaceError:
            return None
        return {
            **{key: definition[key] for key in (
                "name", "description", "mode", "output_kind", "inputs", "instructions",
                "schema", "version", "scope",
            )},
            # A draft is the agent's until a person accepts it (S6); the agent
            # may revise its draft and run it, never accept it.
            "status": skills.status(definition["meta"]),
            **({"script": definition["script"]} if definition.get("script") else {}),
            **({"example": definition["example"]} if definition.get("example") else {}),
            # A skill is run, not produced, so no outcome lists it among what it
            # makes; the record says how to run it instead.
            "run_with": {
                "requested_outcomes": ["skills.ran"],
                "target_refs": [
                    f"skill:{definition['name']}",
                    *(
                        f"<{item['kind']} ref: {item['name']}>"
                        for item in definition["inputs"]
                    ),
                ],
                "instruction": "optional: what the auditor wants this time",
                # An over_notes skill reads each document's section notes,
                # which the document analysis writes; it never writes them.
                **(
                    {
                        "needs": (
                            "each document's section notes: request "
                            "documents.analysis_chunks_ready for a document "
                            "that has none yet"
                        )
                    }
                    if definition["mode"] == "over_notes"
                    else {}
                ),
            },
            **({"note_fields": definition["note_fields"]} if definition["note_fields"] else {}),
        }
    if kind == "analysis_summary":
        from .. import analysis_memos

        return copy.deepcopy(analysis_memos.get(workspace, item_id))
    return None


#: Creating actions whose artifact is a file record, by the snapshot kind
#: that reads it back.
_FILE_CREATE_KINDS = {
    "create_requirement_register": "requirement_register",
    "create_rcm_matrix": "rcm_matrix",
    "create_file": "file",
}


def expected_postcondition(action: dict) -> dict:
    """Deterministic postcondition persisted before a mutation is called."""
    type_, args = action["type"], action.get("args") or {}
    if type_.startswith("delete_"):
        return {"absent": True}
    create_kinds = {
        "create_rcm_row": "rcm", "create_procedure": "procedure", "create_finding": "finding",
        "draft_finding_from_observation": "finding",
        "create_document_test": "doctest", "create_validation_rules": "ruleset",
        "create_custom_analysis": "analysis", "create_join": "table",
        "create_data_test": "datatest",
    }
    if type_ in create_kinds:
        item_id = args.get("name") if type_ == "create_join" else args.get("id")
        ignored = {"agent_run_id", "created_by", "created", "updated", "source", "sha1"}
        return {"kind": create_kinds[type_], "id": item_id, "fields": {k: v for k, v in args.items() if k not in ignored}}
    if type_ in _FILE_CREATE_KINDS:
        # A register or matrix keeps its parts under ``content``; its title is
        # the field the record and the arguments both carry as given.
        return {
            "kind": _FILE_CREATE_KINDS[type_], "id": args.get("id"),
            "fields": {"title": str(args.get("title") or "").strip()},
        }
    if type_ == "draft_skill":
        try:
            version = skills_store.validate_definition(
                str(args.get("skill_md") or ""), schema=args.get("schema"), script=args.get("script"),
            )["version"]
        except WorkspaceError:
            version = None
        return {"kind": "skill", "id": args.get("id"), "fields": {"version": version, "status": "draft"}}
    if type_ == "revise_file":
        return {"fields": {
            **({"content": args["content"]} if args.get("content") is not None else {}),
            **({"title": str(args["title"]).strip()} if args.get("title") is not None else {}),
        }}
    if type_ == "update_planning_context":
        return {"fields": {"context": args.get("changes") or {}}}
    if type_ == "edit_apm":
        return {"fields": {"apm_markdown": args.get("apm_markdown")}}
    if type_ in {"edit_rcm_row", "edit_procedure", "edit_finding", "edit_validation_rules", "edit_custom_analysis", "edit_document_test", "edit_data_test"}:
        return {"fields": dict(args.get("changes") or {})}
    if type_ == "update_test_comparisons":
        return {"fields": {"checks": args.get("checks") or []}}
    if type_ == "append_cycle_assertions":
        return {
            "cycle_assertions": copy.deepcopy(args.get("assertions") or []),
            "placement": copy.deepcopy(args.get("placement")),
        }
    if type_ in {"attach_document_to_test", "detach_document_from_test"}:
        return {"document_id": args.get("document_id"), "attached": type_.startswith("attach_")}
    if type_ == "edit_report":
        return {"fields": dict(args.get("changes") or {})}
    if type_ == "reconcile_report":
        return {"reconcile": args.get("action")}
    if type_ == "accept_consolidation":
        return {"fields": {"decision": "accepted"}}
    if type_ == "dismiss_consolidation":
        return {"fields": {"decision": "dismissed"}}
    return {}


def postcondition_matches(current: dict | None, expected: dict) -> bool:
    if expected.get("absent"):
        return current is None
    if current is None:
        return False
    for key, value in (expected.get("fields") or {}).items():
        if key == "context" and isinstance(value, dict):
            if any((current.get("context") or {}).get(name) != field for name, field in value.items()):
                return False
        elif current.get(key) != value:
            return False
    document_id = expected.get("document_id")
    if document_id:
        attached = document_id in (current.get("document_ids") or [])
        if attached != bool(expected.get("attached")):
            return False
    if expected.get("cycle_assertions") is not None:
        current_assertions = list(
            ((current.get("definition") or {}).get("assertions") or [])
        )
        positions = {
            str(assertion.get("key") or ""): index
            for index, assertion in enumerate(current_assertions)
            if isinstance(assertion, dict)
        }
        for assertion in expected.get("cycle_assertions") or []:
            key = str(assertion.get("key") or "")
            if key not in positions or current_assertions[positions[key]] != assertion:
                return False
        # Exact containment is the durable postcondition. A mixed mutation can
        # update existing assertions in place while inserting only its new keys
        # at ``placement``; treating every submitted key as inserted would make
        # crash reconciliation reject a mutation that committed successfully.
    if expected.get("reconcile") == "replace" and current.get("markdown") != current.get("generated_markdown"):
        return False
    return bool(expected)


def _target_id(action: dict) -> str:
    value = (action.get("target") or {}).get("resolved_id") or (action.get("resolution") or {}).get("resolved_id")
    if not value:
        raise WorkspaceError("Action target has not been resolved.")
    return str(value)


def _receipt(action: dict, item: dict | None = None, *, refs=None, result=None) -> dict:
    return {
        "idempotency_key": action["idempotency_key"],
        "result_refs": list(refs or []),
        "post_sha1": artifact_index.canonical_sha1(item) if item is not None else None,
        "result": result or {},
    }


def canonicalize_action_fields(workspace: Workspace, action: dict) -> None:
    """Canonicalize field-bearing declarative action args before approval/run."""
    type_ = str(action.get("type") or "")
    args = action.get("args")
    if not isinstance(args, dict):
        return
    try:
        parent_args = args.get("changes") if type_ in {"edit_data_test", "edit_document_test"} else args
        if isinstance(parent_args, dict):
            if "rcm_id" in parent_args:
                parent_args["rcm_id"] = artifact_index.canonical_id(
                    parent_args.get("rcm_id"), "rcm"
                )

        if type_ in {"create_data_test", "edit_data_test"}:
            values = parent_args if isinstance(parent_args, dict) else args
            current = None
            if type_ == "edit_data_test":
                target_id = artifact_index.canonical_id(
                    (action.get("target") or {}).get("resolved_id"), "datatest"
                )
                if any(item.get("id") == target_id for item in workspace.data_tests):
                    current = data_tests._record(workspace, target_id)
                    values = {**current, **values}
            # Durable parents can be checked now. Producer-action ids are
            # resolved by the ledger and checked again before execution.
            rcm_id = str(values.get("rcm_id") or "")
            if rcm_id and any(row.get("id") == rcm_id for row in workspace.rcm):
                data_tests._validate_rcm_id(workspace, rcm_id)
            if type_ == "create_data_test":
                engine = str(args.get("engine") or "").strip().lower()
                refs = [] if engine == "polars" else data_tests._table_refs(workspace, args.get("table_refs"))
                spec, _warnings, refs = data_tests._validate_spec(
                    workspace, engine, refs,
                    args.get("spec"),
                )
                args["table_refs"] = refs
                args["spec"] = spec
            elif current is not None and any(
                key in parent_args for key in ("engine", "table_refs", "spec")
            ):
                engine = str(values.get("engine") or "").strip().lower()
                refs = [] if engine == "polars" else data_tests._table_refs(workspace, values.get("table_refs"))
                spec, _warnings, refs = data_tests._validate_spec(
                    workspace, engine, refs,
                    values.get("spec"),
                )
                if "table_refs" in parent_args:
                    parent_args["table_refs"] = refs
                if "spec" in parent_args or "engine" in parent_args or "table_refs" in parent_args:
                    parent_args["spec"] = spec
        elif type_ in {"create_document_test", "edit_document_test"}:
            values = parent_args if isinstance(parent_args, dict) else args
            if type_ == "edit_document_test":
                target_id = artifact_index.canonical_id(
                    (action.get("target") or {}).get("resolved_id"), "doctest"
                )
                try:
                    current = doc_tests.load_test(workspace, target_id)
                except WorkspaceError:
                    current = None
                if current is not None:
                    values = {**current, **values}
            rcm_id = str(values.get("rcm_id") or "")
            if rcm_id and any(row.get("id") == rcm_id for row in workspace.rcm):
                doc_tests._validate_rcm_id(workspace, rcm_id)
        elif type_ == "link_test_to_criterion":
            # Refuses a criterion that is not there, by its own label.
            criteria.test_link(workspace, args.get("criterion_ref"))
        elif type_ == "create_join":
            left, right = args.get("left"), args.get("right")
            if left in workspace.table_names() and right in workspace.table_names():
                args["left_on"] = resolve_columns(
                    args.get("left_on"), workspace.get_frame(left).columns,
                    table=left, error_type=WorkspaceError,
                )
                args["right_on"] = resolve_columns(
                    args.get("right_on"), workspace.get_frame(right).columns,
                    table=right, error_type=WorkspaceError,
                )
        elif type_ == "run_analytics":
            table = args.get("table")
            if table in workspace.table_names():
                args["test"] = analytics.canonical_test_id(args.get("test"))
                args["params"] = analytics.canonicalize_params(
                    workspace.get_frame(table), args.get("test"), args.get("params")
                )
        elif type_ == "create_validation_rules":
            table = args.get("table")
            if table in workspace.table_names() and isinstance(args.get("rules"), list):
                args["rules"] = validation.canonicalize_rules(
                    workspace.get_frame(table), args.get("rules") or [],
                    resolve=workspace.get_frame, strict=True,
                )
                issues = validation.generated_rule_issues(
                    workspace.get_frame(table), args["rules"], resolve=workspace.get_frame
                )
                if issues:
                    raise WorkspaceError(
                        "Generated validation rule failed semantic preflight: " + "; ".join(issues)
                    )
    except WorkspaceError:
        raise
    except ValueError as error:
        raise WorkspaceError(str(error)) from error


def _execute(workspace: Workspace, action: dict, run: dict) -> dict:
    canonicalize_action_fields(workspace, action)
    type_, args = action["type"], action.get("args") or {}
    target_id = None
    if REGISTRY.get(type_).target_kinds:
        target_id = _target_id(action)

    if type_ == "update_planning_context":
        item = workspace.update_planning({"context": args["changes"], "agent_run_id": run["id"], "created_by": "agent"}, agent=True)
        return _receipt(action, item, refs=["planning:apm"])
    if type_ == "edit_apm":
        item = workspace.update_planning({"apm_markdown": args["apm_markdown"], "agent_run_id": run["id"], "created_by": "agent"}, agent=True)
        return _receipt(action, item, refs=["planning:apm"])
    if type_ == "edit_document_text":
        kind = str((action.get("target") or {}).get("kind") or "")
        ref = f"{kind}:{target_id}"
        markdown_artifacts.edit(
            workspace, ref, args["old_str"], args["new_str"],
            expected_sha1=str(args.get("sha1") or ""), run_id=run["id"],
        )
        return _receipt(action, artifact_snapshot(workspace, kind, target_id), refs=[ref])
    if type_ == "create_rcm_row":
        item = workspace.add_rcm({**args, "agent_run_id": run["id"]})
        return _receipt(action, item, refs=[f"rcm:{item['id']}"])
    if type_ == "edit_rcm_row":
        item = workspace.update_rcm(target_id, args["changes"], agent=True, run_id=run["id"])
        return _receipt(action, item, refs=[f"rcm:{target_id}"])
    if type_ == "delete_rcm_row":
        workspace.remove_rcm(target_id, reason=str(args.get("reason") or ""), run_id=run["id"])
        return _receipt(action, refs=[f"rcm:{target_id}"])
    if type_ == "create_procedure":
        item = workspace.add_procedure({**args, "agent_run_id": run["id"]})
        return _receipt(action, item, refs=[f"procedure:{item['id']}"])
    if type_ == "edit_procedure":
        item = workspace.update_procedure(target_id, args["changes"], agent=True)
        return _receipt(action, item, refs=[f"procedure:{target_id}"])
    if type_ == "delete_procedure":
        workspace.remove_procedure(target_id); return _receipt(action, refs=[f"procedure:{target_id}"])
    if type_ == "create_finding":
        item = findings.add(workspace, {**args, "agent_run_id": run["id"]}, source="agent")
        support = findings.support_issues(workspace, item)
        return _receipt(
            action, item, refs=[f"finding:{item['id']}"],
            result={
                "support_complete": not support,
                "report_eligible": bool(item.get("auditor_confirmed")) and not support,
                "support_issues": support,
            },
        )
    if type_ == "draft_finding_from_observation":
        observation = next(
            (item for item in workspace.observations if item.get("id") == target_id),
            None,
        )
        if observation is None:
            raise WorkspaceError(f"Observation '{target_id}' not found.")
        if observation.get("outcome") != "exception":
            raise WorkspaceError(
                "A finding draft requires an exception observation."
            )
        execution_ref = str(observation.get("execution_ref") or "")
        anchor = findings.anchor_from_ref(workspace, execution_ref, run_id=run["id"])
        if anchor is None:
            raise WorkspaceError(
                f"Observation '{target_id}' has no resolvable immutable execution evidence."
            )
        item = findings.add(
            workspace,
            {
                **args,
                "agent_run_id": run["id"],
                "criteria_refs": [criteria.observation_ref(observation)],
                "test_refs": [observation["test_id"]],
                "covered_test_refs": findings.covered_test_refs(
                    workspace, str(observation["id"])
                ),
                "execution_refs": [execution_ref],
                "evidence_refs": [anchor],
                "auditor_confirmed": False,
            },
            source="agent",
        )
        support = findings.support_issues(workspace, item)
        return _receipt(
            action, item, refs=[f"finding:{item['id']}"],
            result={
                "support_complete": not support,
                "report_eligible": False,
                "support_issues": support,
                "auditor_confirmation_required": True,
            },
        )
    if type_ == "edit_finding":
        item = findings.update(workspace, target_id, args["changes"], agent=True, run_id=run["id"])
        return _receipt(action, item, refs=[f"finding:{target_id}"])
    if type_ == "delete_finding":
        findings.remove(workspace, target_id); return _receipt(action, refs=[f"finding:{target_id}"])
    if type_ == "promote_agent_finding":
        item = findings.promote(workspace, args["run_id"], args["finding_id"])
        return _receipt(action, item, refs=[f"finding:{item['id']}"])
    if type_ == "create_join":
        item = workspace.add_join({**args, "agent_run_id": run["id"]})
        return _receipt(action, item, refs=[f"table:{item['name']}"])
    if type_ == "create_validation_rules":
        item = workspace.add_ruleset({**args, "agent_run_id": run["id"]})
        return _receipt(action, item, refs=[f"ruleset:{item['id']}"])
    if type_ == "edit_validation_rules":
        item = workspace.update_ruleset(target_id, args["changes"])
        return _receipt(action, item, refs=[f"ruleset:{target_id}"])
    if type_ == "delete_validation_rules":
        workspace.remove_ruleset(target_id)
        return _receipt(action, refs=[f"ruleset:{target_id}"])
    if type_ == "run_validation_rules":
        ruleset = artifact_snapshot(workspace, "ruleset", target_id)
        result = validation.run_rules(workspace.get_frame(ruleset["table"]), ruleset["rules"], ruleset["table"], resolve=workspace.get_frame)
        workspace.record_run(target_id, result)
        summary = {key: result.get(key) for key in ("run_at", "table", "rows", "verdict", "counts")}
        return _receipt(action, ruleset, refs=[f"ruleset:{target_id}"], result=summary)
    if type_ == "run_analytics":
        result = analytics.run_test(
            workspace.get_frame(args["table"]), args["test"], args.get("params") or {},
            source=workspace.frame_source(),
        )
        model_result = {"title": result.title, "verdict": result.verdict, "verdict_text": result.verdict_text, "stats": result.stats}
        if result.summary is not None:
            model_result["summary"] = model_context.project_frame(result.summary)
        return _receipt(action, result=model_result)
    if type_ == "create_data_test":
        item = data_tests.create(workspace, {**args, "agent_run_id": run["id"]})
        return _receipt(action, item, refs=[f"datatest:{item['id']}"])
    if type_ == "edit_data_test":
        item = data_tests.update(workspace, target_id, args["changes"], agent=True, run_id=run["id"])
        return _receipt(action, item, refs=[f"datatest:{target_id}"])
    if type_ == "delete_data_test":
        data_tests.remove(workspace, target_id)
        return _receipt(action, refs=[f"datatest:{target_id}"])
    if type_ == "run_data_test":
        item = data_tests._record(workspace, target_id)
        result = data_tests.run(workspace, target_id)
        safe = {
            key: result.get(key)
            for key in (
                "id", "data_test_id", "rcm_id", "status",
                "verdict", "verdict_text", "statistics", "exception_count",
                "semantic_valid", "semantic_issues", "result_sha1",
            )
        }
        return _receipt(
            action, item,
            refs=[f"datatest:{target_id}", f"datatest:{target_id}:{result['id']}"],
            result=safe,
        )
    if type_ == "link_test_to_criterion":
        # The stores apply a finding's rule: a row is stored as ``rcm_id``,
        # any other criterion as ``criterion_ref``, and an empty ref unlinks.
        criterion = str(args.get("criterion_ref") or "").strip()
        changes = {"criterion_ref": criterion}
        if (action.get("target") or {}).get("kind") == "datatest":
            item = data_tests.update(workspace, target_id, changes, agent=True, run_id=run["id"])
            ref = f"datatest:{target_id}"
        else:
            item = doc_tests.update_test(workspace, target_id, changes, agent=True, run_id=run["id"])
            ref = f"doctest:{target_id}"
        return _receipt(
            action, item, refs=[ref, *([criteria.normalize(criterion)] if criterion else [])]
        )
    if type_ in _REGISTER_ACTIONS:
        return _REGISTER_ACTIONS[type_](workspace, action, run, target_id)
    if type_ in _MATRIX_ACTIONS:
        return _MATRIX_ACTIONS[type_](workspace, action, run)
    if type_ in _FILE_ACTIONS:
        return _FILE_ACTIONS[type_](workspace, action, run, target_id)
    if type_ == "delete_custom_analysis":
        workspace.remove_analysis(target_id)
        return _receipt(action, refs=[f"analysis:{target_id}"])
    if type_ == "create_custom_analysis":
        sandbox.run(str((args.get("spec") or {}).get("code") or ""), {name: workspace.get_frame(name) for name in workspace.table_names()})
        item = workspace.add_analysis({**args, "kind": "python", "agent_run_id": run["id"], "source": "ai"})
        return _receipt(action, item, refs=[f"analysis:{item['id']}"])
    if type_ == "edit_custom_analysis":
        changes = args["changes"]
        if "spec" in changes:
            sandbox.run(str((changes["spec"] or {}).get("code") or ""), {name: workspace.get_frame(name) for name in workspace.table_names()})
        item = workspace.update_analysis(target_id, changes, agent=True, run_id=run["id"])
        return _receipt(action, item, refs=[f"analysis:{target_id}"])
    if type_ == "run_custom_analysis":
        item = artifact_snapshot(workspace, "analysis", target_id)
        result, stdout = sandbox.run(item["spec"]["code"], {name: workspace.get_frame(name) for name in workspace.table_names()})
        return _receipt(action, item, refs=[f"analysis:{target_id}"], result={"frame": model_context.project_frame(result), "stdout": (stdout or "")[:4_000], "stdout_truncated": len(stdout or "") > 4_000})
    if type_ == "create_document_test":
        kind = args.get("kind")
        # Explicitly planned items already have durable IDs allocated by the
        # ledger so later actions can target them. Preserve those items rather
        # than invoking a convenience builder that would replace them and
        # invalidate the graph's child-item references.
        builder = doc_tests.create_test if args.get("items") else {
            "vouching": doc_tests.build_vouching,
            "attribute": doc_tests.build_attribute,
            "review": doc_tests.build_review,
            "qa": doc_tests.build_qa,
        }.get(kind, doc_tests.create_test)
        item = builder(workspace, args)
        return _receipt(action, item, refs=[f"doctest:{item['id']}"])
    if type_ == "edit_document_test":
        item = doc_tests.update_test(workspace, target_id, args["changes"], agent=True, run_id=run["id"])
        return _receipt(action, item, refs=[f"doctest:{target_id}"])
    if type_ == "append_cycle_assertions":
        outcome = doc_tests.append_cycle_assertions(
            workspace,
            target_id,
            expected_test_sha1=args["expected_test_sha1"],
            assertions=args["assertions"],
            placement=args.get("placement"),
            actor=f"agent:{run['id']}",
        )
        return _receipt(
            action,
            outcome["test"],
            refs=[f"doctest:{target_id}"],
            result=outcome["mutation"],
        )
    if type_ == "delete_document_test":
        doc_tests.remove_test(workspace, target_id); return _receipt(action, refs=[f"doctest:{target_id}"])
    if type_ in {"attach_document_to_test", "detach_document_from_test", "update_test_comparisons"}:
        test_id, _, item_id = target_id.partition(":")
        if type_ == "attach_document_to_test": item = doc_tests.attach_document(workspace, test_id, item_id, args["document_id"])
        elif type_ == "detach_document_from_test": item = doc_tests.detach_document(workspace, test_id, item_id, args["document_id"])
        elif type_ == "update_test_comparisons": item = doc_tests.update_comparisons(workspace, test_id, item_id, args["checks"])
        return _receipt(action, item, refs=[f"doctest:{test_id}", f"doctest_item:{target_id}"])
    if type_ == "generate_rcm_working_paper":
        item = working_papers.generate_rcm(workspace, target_id)
        return _receipt(
            action, item, refs=[f"rcm:{target_id}"],
            result={key: item[key] for key in ("rcm_id", "generated_at", "source_sha1")},
        )
    if type_ == "generate_working_paper":
        item = working_papers.draft_results(workspace, target_id)
        rendered = working_papers.render(workspace, target_id)
        return _receipt(action, item, refs=[f"procedure:{target_id}"], result={k: rendered[k] for k in ("generated_at", "source_sha1", "procedure_id")})
    if type_ == "edit_report":
        item = report.update(workspace, args["changes"])
        return _receipt(action, report.hydrate(workspace), refs=["report:working"], result={"edited": item.get("edited")})
    if type_ == "reconcile_report":
        item = report.reconcile(workspace, args["action"])
        return _receipt(action, report.hydrate(workspace), refs=["report:working"], result={"edited": item.get("edited")})
    if type_ == "run_report_quality":
        result = report.quality_checks(workspace)
        return _receipt(action, result={"ok": result["ok"], "issues": result["issues"]})
    if type_ == "classify_import_batch":
        batch = intake.load_batch(workspace, args["batch_id"])
        missing = [item for item in batch.get("items") or [] if not item.get("classification")]
        if missing:
            intake.merge_model_classifications(
                batch, [intake.deterministic_classification(item) for item in missing]
            )
        intake.save_batch(workspace, batch)
        return _receipt(action, result={"batch_id": batch["id"], "items": len(batch.get("items") or [])})
    if type_ == "apply_import_batch":
        result = intake.apply_batch(workspace, args["batch_id"], args.get("decisions"))
        return _receipt(action, result={key: result.get(key) for key in ("id", "status", "summary")})
    if type_ in {"accept_consolidation", "dismiss_consolidation"}:
        return _decide_consolidation(workspace, action, run, target_id)
    if type_ == "undo_action":
        from . import store
        source_run_id = str(args.get("run_id") or run["id"])
        source_run = run if source_run_id == run["id"] else store.load_run(workspace, source_run_id)
        source = next((item for item in source_run.get("actions") or [] if item["id"] == args["action_id"]), None)
        if source is None or source.get("status") != "succeeded":
            raise WorkspaceError("The action to undo was not found or did not succeed.")
        source_definition = REGISTRY.get(source["type"], source["definition_version"])
        if source_definition.risk != "reversible_mutation":
            raise WorkspaceError("That action is not eligible for undo.")
        snapshot_ref = ((source.get("precondition") or {}).get("snapshot"))
        if not snapshot_ref:
            raise WorkspaceError("That action has no retained before snapshot.")
        kind = (source.get("target") or {}).get("kind")
        item_id = (source.get("target") or {}).get("resolved_id")
        current = artifact_snapshot(workspace, kind, item_id)
        if artifact_index.canonical_sha1(current) != (source.get("receipt") or {}).get("post_sha1"):
            raise WorkspaceError("The artifact changed after the original action; undo would overwrite newer work.")
        before = store.read_sidecar(workspace, source_run_id, snapshot_ref)
        restored = _restore_snapshot(workspace, kind, item_id, before)
        return _receipt(action, restored, refs=[f"{kind}:{item_id}"], result={"undid_action_id": source["id"]})
    raise WorkspaceError(f"Action '{type_}' has no executor.")


def _decide_consolidation(workspace: Workspace, action: dict, run: dict, group_id: str) -> dict:
    """Accept or dismiss one suggested group, as the Findings page does.

    Accepting follows :func:`finding_consolidation.apply_group`: a group none
    of whose members is drafted is marked and drafted once, as one finding,
    the next time findings are drafted; a group with drafts already written
    merges them and leaves the lead's narrative pending a redraft. The receipt
    says which, because the two leave different work behind. Who decided is
    the run's mode: a permission run's approval is the auditor's answer, an
    auto run's is the agent's.
    """
    args = action.get("args") or {}
    basis = finding_consolidation.basis_sha1(workspace)
    group = next(
        (item for item in finding_consolidation.current_groups(workspace) if item.get("group_id") == group_id),
        None,
    )
    if group is None:
        raise WorkspaceError(
            f"Consolidation group '{group_id}' is not in the current suggestions; "
            "the exceptions have changed since the review, so review them again."
        )
    if group.get("decision"):
        raise WorkspaceError(f"Consolidation group '{group_id}' was already {group['decision']}.")
    decided_by = "agent" if run.get("mode") == "auto" else "auditor"
    refs = [f"consolidation:{group_id}", *(f"observation:{value}" for value in group.get("observation_ids") or [])]
    if action["type"] == "dismiss_consolidation":
        finding_consolidation.decide(workspace, basis, group_id, "dismissed", decided_by=decided_by)
        result = {"decision": "dismissed", "next": "Each member is drafted as its own finding."}
    else:
        lead = finding_consolidation.apply_group(
            workspace,
            group,
            basis=basis,
            lead_observation_id=str(args.get("lead_observation_id") or "") or None,
            title=str(args.get("title") or "") or None,
            decided_by=decided_by,
            include_confirmed=bool(args.get("include_confirmed")),
        )
        finding_consolidation.decide(workspace, basis, group_id, "accepted", decided_by=decided_by)
        if lead is not None:
            refs.append(f"finding:{lead['id']}")
            result = {
                "decision": "accepted",
                "merged_into": lead["id"],
                "narrative_pending": True,
                "absorbed": [
                    str(value) for value in (lead.get("consolidation") or {}).get("members") or []
                ],
                "next": (
                    f"The members were already drafted and are merged into {lead['id']}; "
                    f"its narrative is redrafted by requesting findings.drafted naming finding:{lead['id']}. "
                    "The absorbed findings are kept as the record of each member's control and are "
                    "reported under the lead: they are not duplicates, and are not deleted."
                ),
            }
        else:
            result = {
                "decision": "accepted",
                "narrative_pending": False,
                "next": "No member was drafted yet; the group is drafted as one finding the next time findings.drafted runs.",
            }
    return _receipt(action, artifact_snapshot(workspace, "consolidation", group_id), refs=refs, result=result)


def _reconcile(workspace: Workspace, action: dict) -> str:
    target = action.get("target") or {}
    kind = target.get("kind")
    item_id = target.get("resolved_id") or (action.get("resolution") or {}).get("resolved_id")
    args = action.get("args") or {}
    if action["type"] == "edit_document_text":
        # The edit's result is not known before it runs, so it is recognised
        # from the text: the passage it removed is gone and the one it wrote is
        # there. The document as it was read means it never ran.
        try:
            text, _label = markdown_artifacts.document_text(workspace, f"{kind}:{item_id}")
        except WorkspaceError:
            return "conflict"
        if markdown_artifacts.text_sha1(text) == str(args.get("sha1") or ""):
            return "retry"
        old, new = str(args.get("old_str") or ""), str(args.get("new_str") or "")
        if new in text and (old not in text or old in new):
            return "already_applied"
        return "conflict"
    create_kinds = {
        "create_rcm_row": "rcm", "create_procedure": "procedure", "create_finding": "finding",
        "draft_finding_from_observation": "finding",
        "create_document_test": "doctest", "create_validation_rules": "ruleset",
        "create_custom_analysis": "analysis",
        "create_data_test": "datatest",
    }
    if action["type"] == "create_join":
        create_kinds[action["type"]] = "table"
    create_kinds.update(_FILE_CREATE_KINDS)
    create_kinds["draft_skill"] = "skill"
    if action["type"] in create_kinds:
        identity = args.get("name") if action["type"] == "create_join" else args.get("id")
        existing = artifact_snapshot(workspace, create_kinds[action["type"]], str(identity or ""))
        if existing is None:
            return "retry"
        return "already_applied" if postcondition_matches(existing, action.get("postcondition") or {}) else "conflict"
    current = artifact_snapshot(workspace, str(kind), str(item_id)) if kind and item_id else None
    if action["type"].startswith("delete_"):
        return "already_applied" if current is None else "retry"
    if postcondition_matches(current, action.get("postcondition") or {}):
        return "already_applied"
    receipt = action.get("receipt") or {}
    if current is not None and receipt.get("post_sha1") == artifact_index.canonical_sha1(current):
        return "already_applied"
    pre = action.get("precondition") or {}
    if current is not None and pre.get("artifact_sha1") == artifact_index.canonical_sha1(current):
        return "retry"
    return "conflict" if pre else "retry"


def _restore_snapshot(workspace: Workspace, kind: str, item_id: str, before: dict) -> dict:
    if kind == "planning":
        workspace.planning = copy.deepcopy(before); workspace.save(); return workspace.planning
    collections = {
        "rcm": workspace.rcm, "procedure": workspace.work_program, "finding": workspace.findings,
        "analysis": workspace.analyses, "ruleset": workspace.rulesets,
        "datatest": workspace.data_tests, "observation": workspace.observations,
    }
    if kind in collections:
        collection = collections[kind]
        index = next((position for position, item in enumerate(collection) if str(item.get("id")) == item_id), None)
        if index is None:
            raise WorkspaceError("The artifact to restore no longer exists.")
        collection[index] = copy.deepcopy(before); workspace.save(); return collection[index]
    if kind == "doctest":
        return doc_tests.save_test(workspace, copy.deepcopy(before))
    if kind == "doctest_item":
        test_id, _, child_id = item_id.partition(":")
        test = doc_tests.load_test(workspace, test_id)
        index = next((position for position, item in enumerate(test["items"]) if item["id"] == child_id), None)
        if index is None:
            raise WorkspaceError("The document-test item to restore no longer exists.")
        test["items"][index] = copy.deepcopy(before); doc_tests.save_test(workspace, test); return test["items"][index]
    if kind == "report":
        workspace.report = copy.deepcopy(before); workspace.save(); return workspace.report
    if kind == "requirement_register":
        held = workspace.requirement_registers
        index = next((position for position, item in enumerate(held) if str(item.get("id")) == item_id), None)
        if index is None:
            raise WorkspaceError("The register to restore no longer exists.")
        held[index] = copy.deepcopy(before); workspace.save(); return held[index]
    if kind == "file":
        held = workspace.files
        index = next((position for position, item in enumerate(held) if str(item.get("id")) == item_id), None)
        if index is None:
            raise WorkspaceError("The file to restore no longer exists.")
        held[index] = copy.deepcopy(before); workspace.save(); return held[index]
    if kind == "consolidation":
        # Only a dismissal is undone this way: an acceptance marked
        # observations or merged findings, which a group record cannot restore.
        if before.get("decision"):
            raise WorkspaceError("Only a dismissed consolidation can be undone.")
        finding_consolidation.reopen(workspace, finding_consolidation.basis_sha1(workspace), item_id)
        return artifact_snapshot(workspace, "consolidation", item_id)
    raise WorkspaceError("This artifact kind cannot be restored by undo.")


def _schema(required=(), properties=None) -> dict:
    return {"type": "object", "required": list(required), "properties": properties or {}, "additionalProperties": True}


OBJ = {"type": "object"}; STR = {"type": "string"}; ARR = {"type": "array"}
ARR_STR = {"type": "array", "items": STR}
PYTHON_SPEC = {
    "type": "object", "required": ["code"],
    "properties": {"code": {
        "type": "string",
        "description": (
            "In-memory Polars only: pl and workspace tables are already available; "
            "no imports or file I/O; assign the aggregate output to result."
        ),
    }},
    "additionalProperties": True,
}
RULE_SPEC = {
    "type": "object", "required": ["check"],
    "properties": {
        "column": STR,
        "check": {"type": "string", "enum": list(validation.CHECKS)},
        "params": OBJ,
    },
    "additionalProperties": True,
}


def _register(
    type_: str,
    description: str,
    risk: str,
    targets=(),
    required=(),
    properties=None,
    model="none",
    failure="stop_dependents",
    planning_significant=False,
):
    REGISTRY.register(ActionDefinition(
        type_, 1, description, _schema(required, properties), {"type": "object"}, tuple(targets),
        risk, model, failure, _execute,
        _reconcile if risk not in {"read", "compute"} else None,
        lambda result: result,
        planning_significant,
    ))


_register("update_planning_context", "Update engagement planning context", "reversible_mutation", ("planning",), ("changes",), {"changes": OBJ})
_register("edit_apm", "Edit APM content", "reversible_mutation", ("planning",), ("apm_markdown",), {"apm_markdown": STR}, model="draft")
# One exact passage of a long document, the way an editor changes a file: the
# passage must occur once, the document must be the one that was read (``sha1``
# from read_document or search_work_product), and the template's sections must
# survive. The memorandum is ``planning:apm``, the report ``report:working``.
_register(
    "edit_document_text",
    "Replace one exact passage of the memorandum, a finding's narrative, the "
    "report or a Markdown file",
    "reversible_mutation",
    ("planning", "finding", "report", "file"),
    ("old_str", "new_str", "sha1"),
    {"old_str": STR, "new_str": STR, "sha1": STR},
    model="draft",
)
_register(
    "create_rcm_row",
    "Create one complete RCM row; file_id names the matrix it belongs in "
    "(MTX-…), omitted for the default",
    "create", required=("risk",),
    properties={
        "file_id": STR, "process": STR, "risk": STR,
        "risk_rating": {"type": "string", "enum": ["low", "medium", "high", "critical"]},
        "business_cycle": STR, "control_attributes": ARR,
        "control": STR, "control_type": STR, "test_procedure": STR,
    },
)
_register("edit_rcm_row", "Edit one RCM row", "reversible_mutation", ("rcm",), ("changes",), {"changes": OBJ})
_register("delete_rcm_row", "Delete one RCM row", "destructive", ("rcm",), properties={"reason": STR})
_register(
    "create_procedure", "Legacy compatibility: create an audit procedure", "create", required=("objective",),
    properties={
        "rcm_refs": ARR, "objective": STR, "criteria": STR, "steps": ARR,
        "method": STR, "expected_evidence": STR,
    },
)
_register("edit_procedure", "Legacy compatibility: edit an audit procedure", "reversible_mutation", ("procedure",), ("changes",), {"changes": OBJ})
_register("delete_procedure", "Legacy compatibility: delete an audit procedure", "destructive", ("procedure",))
_register(
    "create_join", "Create a validated table join", "create",
    required=("name", "left", "right", "left_on", "right_on"),
    properties={
        "name": STR, "left": STR, "right": STR,
        "left_on": ARR_STR, "right_on": ARR_STR,
        "how": {"type": "string", "enum": list(JOIN_TYPES)},
    },
)
_register(
    "create_validation_rules", "Create validation rules", "create",
    required=("title", "table", "rules"),
    properties={"title": STR, "table": STR, "rules": {"type": "array", "items": RULE_SPEC}},
)
_register("edit_validation_rules", "Edit validation rules", "reversible_mutation", ("ruleset",), ("changes",), {"changes": OBJ})
_register("delete_validation_rules", "Delete a validation ruleset", "destructive", ("ruleset",))
_register("run_validation_rules", "Run a saved validation ruleset", "compute", ("ruleset",))
_register(
    "run_analytics", "Run a library audit analytic", "compute",
    required=("table", "test"),
    properties={
        "table": STR,
        "test": {"type": "string", "enum": list(analytics.ANALYTICS)},
        "params": OBJ,
    },
)
#: The shape a Polars Data Test's spec must have, stated in full because the
#: loop otherwise learns it one refusal at a time: in the 6d spike every test
#: written by hand cost five or six failed calls before this was spelled out.
#: Nothing at the top is required: the analytics and validation engines, kept
#: for definitions an auditor wrote, take their own specs.
DATA_TEST_SPEC = {
    "type": "object",
    "description": (
        "For engine polars: {schema_version: 2, steps: [...]}, each step run on "
        "its own; the test's exceptions are the rows the steps return. A single "
        "spec.code is refused."
    ),
    "properties": {
        "schema_version": {"type": "integer", "enum": [2]},
        "steps": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["label", "instruction", "code"],
                "properties": {
                    "label": {"type": "string", "description": "A short name for the step."},
                    "instruction": {
                        "type": "string",
                        "description": "What the step checks, in one sentence an auditor can follow.",
                    },
                    "code": {
                        "type": "string",
                        "description": (
                            "In-memory Polars: pl and every workspace table (by "
                            "name, or tables['name']) are already defined; no "
                            "imports or file I/O. Assign only the exception rows "
                            "(the rows that fail the check) to result; an empty "
                            "frame means no exceptions."
                        ),
                    },
                    "population": {
                        "type": "string",
                        "description": (
                            "The name of the one workspace table the step makes "
                            "a statement about, exactly as named. Optional."
                        ),
                    },
                },
            },
        },
    },
}
_register(
    "create_data_test",
    "Create a durable Data Test definition. Link it to an RCM row with rcm_id, "
    "or to any criterion afterwards with link_test_to_criterion",
    "create",
    required=("title", "objective", "engine", "table_refs", "spec"),
    properties={
        "rcm_id": STR, "title": STR, "objective": STR, "criteria": STR,
        "engine": {
            "type": "string", "enum": sorted(data_tests.ENGINES),
            "description": "polars for a test you write.",
        },
        "table_refs": ARR_STR, "spec": DATA_TEST_SPEC,
    },
)
_register("edit_data_test", "Edit a durable Data Test definition", "reversible_mutation", ("datatest",), ("changes",), {"changes": OBJ})
_register("delete_data_test", "Delete a durable Data Test definition", "destructive", ("datatest",))
_register(
    "run_data_test",
    "Execute a Data Test and preserve its immutable bounded result",
    "compute",
    ("datatest",),
    model="interpret_result",
    planning_significant=True,
)
_register(
    "link_test_to_criterion",
    "Link a test to the criterion it tests — an RCM row (rcm:<id>) or a "
    "requirement register item (requirement:<register>/<item>) — or unlink it "
    "by passing an empty criterion_ref",
    "reversible_mutation", ("datatest", "doctest"), ("criterion_ref",),
    {"criterion_ref": STR},
)
# -- requirement registers and matrices (framework step 6b) ------------------
#
# The loop's vocabulary for engagements that are not only a matrix. A register
# is the action target, so its precondition, receipt and undo work as they do
# for every artifact; a matrix and the criteria declaration take their ids as
# arguments. Every write is stamped as the run's, never as a person's: the
# stores stamp whoever is editing, and an agent thread has no editor.
def _restamped(workspace: Workspace, record: dict, prior: dict | None, action: dict, run: dict) -> dict:
    record["provenance"] = (
        artifact_provenance.edited_by_run(prior, run_id=run["id"], action=action["type"])
        if prior is not None
        else artifact_provenance.authored_by_run(run_id=run["id"], action=action["type"])
    )
    workspace.save()
    return record


def _register_receipt(workspace, action, run, register_id, prior, item_ids=(), result=None) -> dict:
    record = _restamped(workspace, requirement_registers.get(workspace, register_id), prior, action, run)
    return _receipt(
        action, record,
        refs=[
            f"requirement_register:{register_id}",
            *(requirement_registers.ref(register_id, str(item_id)) for item_id in item_ids),
        ],
        result=result,
    )


def _register_column(record: dict, value: object) -> dict:
    """A column by its id, else by its title as the page shows it."""

    text = str(value or "").strip()
    columns = requirement_registers.columns(record)
    found = next((column for column in columns if column["id"] == text), None) or next(
        (column for column in columns if column["title"].casefold() == text.casefold()), None
    )
    if found is None:
        raise WorkspaceError(
            f"The register has no column '{text}'; it has "
            + ", ".join(f"{column['id']} ({column['title']})" for column in columns) + "."
        )
    return found


def _create_requirement_register(workspace, action, run, _target_id) -> dict:
    args = action.get("args") or {}
    # A column may be named by its title alone, as the loop first wrote it.
    columns = [
        {"title": column} if isinstance(column, str) else column
        for column in args.get("columns") or ()
    ]
    record = requirement_registers.create(
        workspace,
        title=args.get("title"),
        description=args.get("description") or "",
        columns=columns or None,
        items=args.get("items") or (),
        register_id=args["id"],
    )
    _restamped(workspace, record, None, action, run)
    return _receipt(
        action, record, refs=[f"requirement_register:{record['id']}"],
        result={"items": len(requirement_registers.items(record))},
    )


def _add_requirement_items(workspace, action, run, register_id) -> dict:
    prior = copy.deepcopy(requirement_registers.get(workspace, register_id))
    added = requirement_registers.add_items(workspace, register_id, (action.get("args") or {})["items"])
    ids = [item["id"] for item in added]
    return _register_receipt(workspace, action, run, register_id, prior, ids, result={"added": ids})


def _edit_requirement_item(workspace, action, run, register_id) -> dict:
    args = action.get("args") or {}
    changes = dict(args.get("changes") or {})
    unknown = sorted(set(changes) - set(requirement_registers.REQUIREMENT_FIELDS))
    if unknown or not changes:
        raise WorkspaceError(
            "A requirement's changes name its fields: "
            + ", ".join(requirement_registers.REQUIREMENT_FIELDS) + "."
        )
    prior = copy.deepcopy(requirement_registers.get(workspace, register_id))
    requirement_registers.update_item(workspace, register_id, str(args["item_id"]), changes)
    return _register_receipt(workspace, action, run, register_id, prior, [args["item_id"]])


def _remove_requirement_item(workspace, action, run, register_id) -> dict:
    item_id = str((action.get("args") or {})["item_id"])
    prior = copy.deepcopy(requirement_registers.get(workspace, register_id))
    requirement_registers.remove_item(workspace, register_id, item_id)
    return _register_receipt(workspace, action, run, register_id, prior, result={"removed": item_id})


def _add_register_column(workspace, action, run, register_id) -> dict:
    args = action.get("args") or {}
    prior = copy.deepcopy(requirement_registers.get(workspace, register_id))
    # An assessment column is made by the gap assessment, never by hand.
    column = requirement_registers.add_column(
        workspace, register_id, {key: args[key] for key in ("title", "type", "scale") if key in args}
    )
    return _register_receipt(workspace, action, run, register_id, prior, result={"column": column})


def _set_register_cell(workspace, action, run, register_id) -> dict:
    args = action.get("args") or {}
    record = requirement_registers.get(workspace, register_id)
    column = _register_column(record, args.get("column"))
    item_id = str(args["item_id"])
    item = requirement_registers.get_item(record, item_id)
    if column.get("assessment"):
        raise WorkspaceError(
            f"Column '{column['title']}' is filled by its gap assessment; run "
            "documents.requirements_mapped on this register instead."
        )
    held = (item.get("cells") or {}).get(column["id"]) or {}
    if held.get("by") == "auditor":
        raise WorkspaceError(
            f"The auditor answered '{column['title']}' for requirement '{item_id}'; "
            "that answer is theirs to change."
        )
    prior = copy.deepcopy(record)
    values = {key: args[key] for key in ("value", "note", "support") if key in args}
    values["detail"] = {"run_id": run["id"]}
    cell = requirement_registers.set_cell(
        workspace, register_id, item_id, column["id"], values, by="model"
    )
    return _register_receipt(workspace, action, run, register_id, prior, [item_id], result={"cell": cell})


_REGISTER_ACTIONS = {
    "create_requirement_register": _create_requirement_register,
    "add_requirement_items": _add_requirement_items,
    "edit_requirement_item": _edit_requirement_item,
    "remove_requirement_item": _remove_requirement_item,
    "add_register_column": _add_register_column,
    "set_register_cell": _set_register_cell,
}


def _matrix_receipt(workspace, action, run, matrix_id, prior) -> dict:
    record = _restamped(workspace, rcm_files.find(workspace, matrix_id), prior, action, run)
    summary = rcm_files._summary(workspace, matrix_id, record)
    return _receipt(
        action, record, refs=[f"file:{summary['file_id']}"],
        result={key: summary[key] for key in ("id", "title", "rows", "drafted", "scope")},
    )


def _create_rcm_matrix(workspace, action, run) -> dict:
    args = action.get("args") or {}
    rcm_files.create(
        workspace,
        title=args.get("title"),
        description=args.get("description") or "",
        drafted=bool(args.get("drafted")),
        scope=args.get("scope"),
        matrix_id=args["id"],
    )
    return _matrix_receipt(workspace, action, run, args["id"], None)


def _edit_rcm_matrix(workspace, action, run) -> dict:
    args = action.get("args") or {}
    matrix_id = str(args["matrix"])
    record = rcm_files.find(workspace, matrix_id)
    if record is None:
        raise WorkspaceError(
            "The default matrix is changed on the planning page."
            if matrix_id == rcm_files.DEFAULT
            else f"Risk and control matrix '{matrix_id}' was not found."
        )
    prior = copy.deepcopy(record)
    rcm_files.update(
        workspace, matrix_id,
        **{key: args[key] for key in ("title", "description", "drafted", "scope") if key in args},
    )
    return _matrix_receipt(workspace, action, run, matrix_id, prior)


def _move_rcm_rows(workspace, action, run) -> dict:
    args = action.get("args") or {}
    priors = {str(row.get("id")): copy.deepcopy(row) for row in workspace.rcm}
    moved = rcm_files.move(workspace, args["row_ids"], str(args["matrix"]))
    for row in moved:
        row["provenance"] = artifact_provenance.edited_by_run(
            priors.get(str(row.get("id"))), run_id=run["id"], action=action["type"]
        )
    workspace.save()
    return _receipt(
        action, refs=[f"rcm:{row['id']}" for row in moved],
        result={"moved": [row["id"] for row in moved], "matrix": args["matrix"]},
    )


def _set_criteria_sources(workspace, action, run) -> dict:
    payload = criteria.set_sources(workspace, (action.get("args") or {}).get("sources") or [])
    return _receipt(
        action, refs=[f"file:{value}" for value in payload["sources"]],
        result={"sources": payload["sources"], "declared": payload["declared"]},
    )


_MATRIX_ACTIONS = {
    "create_rcm_matrix": _create_rcm_matrix,
    "edit_rcm_matrix": _edit_rcm_matrix,
    "move_rcm_rows": _move_rcm_rows,
    "set_criteria_sources": _set_criteria_sources,
}

REQUIREMENT_ITEM = {
    "type": "object", "required": ["requirement"],
    "properties": {"id": STR, **{field: STR for field in requirement_registers.REQUIREMENT_FIELDS}},
}
_register(
    "create_requirement_register",
    "Create a requirement register: requirements on the left, answer columns "
    "on the right (one Response column unless columns are given). A checklist "
    "is a register the auditor answers",
    "create", required=("title",),
    properties={
        "title": STR, "description": STR,
        "items": {"type": "array", "items": REQUIREMENT_ITEM},
        "columns": {
            "type": "array",
            "description": "Answer columns, each a title or {title, type: result|text, scale}.",
        },
    },
)
_register(
    "add_requirement_items", "Add requirements to a register", "reversible_mutation",
    ("requirement_register",), ("items",), {"items": {"type": "array", "items": REQUIREMENT_ITEM}},
)
_register(
    "edit_requirement_item", "Edit one requirement's fields in a register", "reversible_mutation",
    ("requirement_register",), ("item_id", "changes"), {"item_id": STR, "changes": OBJ},
)
_register(
    "remove_requirement_item", "Remove one requirement from a register", "destructive",
    ("requirement_register",), ("item_id",), {"item_id": STR},
)
_register(
    "add_register_column",
    "Add an answer column to a register: type result (on a scale: response "
    "yes/partly/no/n/a, or coverage) or text",
    "reversible_mutation", ("requirement_register",), ("title",),
    {"title": STR, "type": {"type": "string", "enum": list(requirement_registers.COLUMN_TYPES)},
     "scale": {"type": "string", "enum": sorted(requirement_registers.SCALES)}},
)
_register(
    "set_register_cell",
    "Answer one requirement in one column (by column id or title), with an "
    "optional note; recorded as the agent's answer. Never overwrites the "
    "auditor's answer or a gap-assessment column",
    "reversible_mutation", ("requirement_register",), ("item_id", "column"),
    {"item_id": STR, "column": STR, "value": STR, "note": STR, "support": ARR_STR},
)
_register(
    "create_rcm_matrix",
    "Create another risk and control matrix. drafted: the agent writes its "
    "cycle and rows for the focus its title and description name; otherwise it "
    "is filled by hand or import. scope: {tables, documents, memos} it covers",
    "create", required=("title",),
    properties={"title": STR, "description": STR, "drafted": {"type": "boolean"}, "scope": OBJ},
)
_register(
    "edit_rcm_matrix", "Change a matrix's title, description, drafted flag or scope",
    "reversible_mutation", required=("matrix",),
    properties={"matrix": STR, "title": STR, "description": STR, "drafted": {"type": "boolean"}, "scope": OBJ},
)
_register(
    "move_rcm_rows", "Move RCM rows into another matrix (default, or MTX-…); rows keep their tests and findings",
    "reversible_mutation", required=("row_ids", "matrix"),
    properties={"row_ids": ARR_STR, "matrix": STR},
)
_register(
    "set_criteria_sources",
    "Declare which criteria files the findings and report draw on (rcm.default, "
    "rcm.MTX-…, requirement_register.REG-…); an empty list returns to every file "
    "that holds criteria",
    "reversible_mutation", required=("sources",), properties={"sources": ARR_STR},
)

# -- files the agent writes (framework step 6c) -------------------------------
#
# A Markdown free file: a note, a summary, a request list — what the auditor
# asks for that is no artifact of its own kind. Written and revised as the
# run's, and a draft until a person signs it off; no action signs one off. Its
# ``input_refs`` are its parents, stamped with their hashes, so a file written
# from a finding reads as stale once the finding moves.
def _file_receipt(workspace, action, item, result=None) -> dict:
    return _receipt(
        action, item, refs=[f"file:{item['id']}"],
        result={
            "id": item["id"],
            "title": item.get("title"),
            "review": free_files.review_state(item),
            "sha1": free_files.content_sha1(item),
            **(result or {}),
        },
    )


def _create_file(workspace, action, run, _target_id) -> dict:
    args = action.get("args") or {}
    input_refs = [str(ref).strip() for ref in args.get("input_refs") or () if str(ref).strip()]
    try:
        parents = artifact_hashes.parent_hashes(workspace, input_refs)
    except WorkspaceError as error:
        raise WorkspaceError(f"input_refs: {error}") from error
    provenance = artifact_provenance.authored_by_run(run_id=run["id"], action=action["type"])
    provenance["derived_from"] = parents
    record = free_files.build(
        title=args.get("title"),
        content=args.get("content"),
        content_type="markdown",
        output_kind=str(args.get("output_kind") or "note"),
        input_refs=input_refs,
        provenance=provenance,
        file_id=args["id"],
    )
    return _file_receipt(workspace, action, free_files.add(workspace, record))


def _revise_file(workspace, action, run, file_id) -> dict:
    args = action.get("args") or {}
    record = free_files.get(workspace, file_id)
    before = free_files.review_state(record)["state"]
    item = free_files.revise(
        workspace, file_id,
        expected_sha1=str(args.get("sha1") or ""),
        content=args.get("content"),
        title=args.get("title"),
        provenance=artifact_provenance.edited_by_run(
            record, run_id=run["id"], action=action["type"]
        ),
    )
    after = free_files.review_state(item)["state"]
    return _file_receipt(
        workspace, action, item,
        result=(
            {"note": "The file had been signed off; it now reads as changed since sign-off."}
            if before == "signed_off" and after != "signed_off"
            else None
        ),
    )


# -- skills the agent drafts (framework S6) -----------------------------------
#
# The agent drafts a skill's SKILL.md and schema (or script), runs the draft
# on a sample through ``skills.ran``, and shows the result. A person accepts
# it — adjusted or as it stands, optionally keeping an output as its example —
# on the Files page; no action accepts one, and none writes over a skill a
# person has accepted.
def _draft_skill(workspace, action, run, _target_id) -> dict:
    args = action.get("args") or {}
    meta = skills_store.save_skill(
        workspace,
        skill_md=str(args.get("skill_md") or ""),
        schema=args.get("schema"),
        script=args.get("script"),
        by_run={"run_id": run["id"], "action": action["type"]},
    )
    definition = skills_store.load_skill(workspace, meta["name"], scope="workspace")
    return _receipt(
        action, artifact_snapshot(workspace, "skill", meta["name"]),
        refs=[f"skill:{meta['name']}"],
        result={
            "name": meta["name"],
            "version": meta["version"],
            "status": meta["status"],
            "mode": meta["mode"],
            "inputs": definition["inputs"],
            "note": (
                "Saved as a draft. To try it, run skills.ran with skill:"
                f"{meta['name']} and a sample input the auditor named; the "
                "auditor accepts it on the Files page."
            ),
        },
    )


_FILE_ACTIONS = {
    "create_file": _create_file,
    "revise_file": _revise_file,
    "draft_skill": _draft_skill,
}

_register(
    "create_file",
    "Write a Markdown file: a note, summary, request list or other work "
    "product no other artifact holds. input_refs: the artifacts it was written "
    "from. It is a draft until the auditor signs it off",
    "create", required=("title", "content"),
    properties={"title": STR, "content": STR, "output_kind": STR, "input_refs": ARR_STR},
)
_register(
    "draft_skill",
    "Draft a skill, or revise your own draft: skill_md is SKILL.md — front "
    "matter (name, description, mode single|script|over_notes, output_kind, "
    "inputs [{name, kind document|table|artifact, max}], note_fields for "
    "over_notes) then the instructions; schema is the answer's JSON Schema "
    "(single, over_notes); script is a script skill's Polars, which assigns "
    "the frame it returns to result. A script is given each table it is run "
    "on as tables['<table name>'], keyed by the table's own name "
    "(get_table_schemas lists them), never by the input's name; a skill meant "
    "for other engagements finds its tables in tables.values() by their "
    "columns. A draft until the auditor accepts it; never replaces an "
    "accepted skill",
    "create", required=("skill_md",),
    properties={"skill_md": STR, "schema": OBJ, "script": STR},
)
_register(
    "revise_file",
    "Replace a Markdown file's whole content or its title, against the sha1 "
    "read_document or get_artifact gave. For one passage use edit_document_text",
    "reversible_mutation", ("file",), ("sha1",),
    {"content": STR, "title": STR, "sha1": STR},
)

_register("create_custom_analysis", "Create an in-memory sandboxed Polars analysis (no imports or file I/O; assign result)", "create", required=("title", "spec"), properties={"title": STR, "spec": PYTHON_SPEC}, model="draft")
_register("edit_custom_analysis", "Edit a custom analysis", "reversible_mutation", ("analysis",), ("changes",), {"changes": OBJ}, model="draft")
_register("delete_custom_analysis", "Delete a saved analysis definition", "destructive", ("analysis",))
_register("run_custom_analysis", "Run a saved custom analysis", "compute", ("analysis",))
_register(
    "create_document_test", "Create a document test", "create",
    required=("kind", "title"),
    properties={
        "kind": {"type": "string", "enum": ["vouching", "attribute", "review", "qa"]},
        "title": STR, "items": ARR, "rcm_id": STR, "objective": STR,
        "criteria": STR, "steps": ARR,
        "table": STR, "frozen_fields": ARR_STR, "identifier_fields": ARR_STR,
        "size": {"type": "integer"}, "seed": {"type": "integer"},
        "direction": {"type": "string", "enum": ["vouching", "tracing"]},
        "document_id": STR, "document_ids": ARR_STR, "pages": ARR,
        "questions": ARR_STR, "review_kind": STR, "attributes": ARR,
    },
)
_register("edit_document_test", "Edit a document test", "reversible_mutation", ("doctest",), ("changes",), {"changes": OBJ})
_register(
    "append_cycle_assertions",
    "Append or change typed assertions on one registry-backed Cycle vouch test",
    "reversible_mutation",
    ("doctest",),
    ("expected_test_sha1", "assertions"),
    {
        "expected_test_sha1": STR,
        "assertions": {"type": "array", "items": {"type": "object"}},
        "placement": {
            "type": "object",
            "properties": {"before_key": STR, "after_key": STR},
            "additionalProperties": False,
        },
    },
    model="draft",
)
_register("delete_document_test", "Delete a document test", "destructive", ("doctest",))
# Deleting is offered wherever creating and editing are, so the loop can undo
# its own work in the same vocabulary it did it in. The three below closed that
# asymmetry: a data test, a saved analysis and a validation ruleset could each
# be created and edited by the agent and then only be removed by hand.
_register("attach_document_to_test", "Attach a document to a test item", "reversible_mutation", ("doctest_item",), ("document_id",), {"document_id": STR})
_register("detach_document_from_test", "Detach a document from a test item", "reversible_mutation", ("doctest_item",), ("document_id",), {"document_id": STR})
_register("update_test_comparisons", "Update document-test comparisons", "reversible_mutation", ("doctest_item",), ("checks",), {"checks": ARR})
_register("generate_rcm_working_paper", "Generate an RCM-linked working paper", "compute", ("rcm",))
_register("generate_working_paper", "Legacy compatibility: generate a procedure working paper", "reversible_mutation", ("procedure",))
# The finding's narrative is one Markdown document whose sections the
# workspace's ``finding`` template defines; the sections are not enumerated here
# so a firm can rename them without a schema change.
FINDING_PROPERTIES = {
    "title": STR,
    "severity": {"type": "string", "enum": list(findings.SEVERITIES)},
    "narrative": STR, "cause_pending": {"type": "boolean"},
    "management_response": STR, "rcm_refs": ARR_STR, "criteria_refs": ARR_STR, "test_refs": ARR_STR,
    "procedure_refs": ARR_STR, "execution_refs": ARR_STR, "evidence_refs": ARR,
}
_register("create_finding", "Create an evidence-linked finding", "create", required=("title",), properties=FINDING_PROPERTIES, model="draft")
_register(
    "draft_finding_from_observation",
    "Draft a fully supported finding from an exception observation",
    "create", ("observation",),
    required=("title", "severity", "narrative"),
    properties=FINDING_PROPERTIES,
    model="draft",
)
_register("edit_finding", "Edit one finding", "reversible_mutation", ("finding",), ("changes",), {"changes": OBJ}, model="draft")
_register("delete_finding", "Delete one finding", "destructive", ("finding",))
_register("promote_agent_finding", "Promote an agent observation", "create", required=("run_id", "finding_id"))
_register("edit_report", "Edit report working content", "reversible_mutation", ("report",), ("changes",), {"changes": OBJ}, model="draft")
_register("reconcile_report", "Reconcile generated and edited report content", "broad_rewrite", ("report",), ("action",), {"action": {"type": "string", "enum": ["keep", "replace"]}})
_register("run_report_quality", "Run deterministic report quality checks", "compute")
_register("classify_import_batch", "Classify a staged import batch", "compute", required=("batch_id",), properties={"batch_id": STR}, model="plan")
_register("apply_import_batch", "Apply a classified import batch", "create", required=("batch_id",), properties={"batch_id": STR})
# A suggested consolidation, decided the way the Findings page decides it.
# Accepting is a broad rewrite rather than a reversible mutation: it marks every
# member observation, or merges drafted findings, and is taken apart member by
# member rather than undone. A dismissal only records an answer, and is undone.
_register(
    "accept_consolidation",
    "Accept a suggested consolidation: its exceptions become one finding, or its drafts are merged into one",
    "broad_rewrite",
    ("consolidation",),
    properties={
        "lead_observation_id": STR,
        "title": STR,
        "include_confirmed": {
            "type": "boolean",
            "description": "Required to merge an auditor-confirmed finding; the merged finding is then unconfirmed.",
        },
    },
)
_register(
    "dismiss_consolidation",
    "Dismiss a suggested consolidation so its exceptions are reported as separate findings",
    "reversible_mutation",
    ("consolidation",),
)
_register("undo_action", "Undo an eligible reversible action", "reversible_mutation", required=("action_id",), properties={"action_id": STR, "run_id": STR})

from . import actions_documents as _actions_documents
from . import actions_plan as _actions_plan

_actions_plan.register_all(REGISTRY)
_actions_documents.register_all(REGISTRY)


ACTION_COVERAGE = [
    {"operation": definition.description, "action": definition.type, "risk": definition.risk, "version": definition.version}
    for definition in REGISTRY.all()
]
