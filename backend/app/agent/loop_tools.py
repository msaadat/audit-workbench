"""The steering loop's own tools: plan, run, inspect, rerun, ask, finish.

Every tool here is a *gate*, not a capability. The loop decides what it wants;
this module decides whether that is a thing the framework will do, and then
hands the doing to the machinery that already owns it — the capability
registry's dependency closure, the workflow scheduler, the unit pipeline, the
approval interactions. Nothing here writes an artifact, and nothing here
reaches a provider.

The three rules the guards exist to keep, none of which is left to the prompt:

* A prerequisite cannot be skipped. ``run_outcomes`` materializes through the
  registry, so a request for an outcome whose dependencies are unsatisfied
  either schedules them or reports them blocked.
* Whole-workspace regeneration stays an explicit human ask. ``force`` over the
  whole workspace is refused unless the auditor's own words asked for it.
* A unit gets one second chance. ``rerun_units`` refuses a unit this loop has
  already rerun, so a failure the model cannot read its way out of stops rather
  than spending the child budget on the same rejection.
"""

from __future__ import annotations

import difflib
import json
import uuid
from collections.abc import Mapping
from typing import Any

from .. import chat_results, planning_delta
from ..workspaces import Workspace, WorkspaceError
from . import actions as action_catalog
from . import capabilities as audit_capabilities
from . import execution_plan, file_graph, ledger, narration, routing, store, workflow
from .runtime.unit_pipeline import UnitSidecarStore, UnitSidecarValidationError

#: How much of a rejected response the loop is shown. Enough to see the shape
#: of what went wrong, not enough to re-read the whole draft.
MAX_RESPONSE_EXCERPT_CHARS = 600
MAX_VALIDATION_ERRORS = 8
MAX_VALIDATION_ERROR_CHARS = 2_000
#: A whole-workspace target. Named because it is what the force guard is about.
WORKSPACE_TARGET = "workspace:current"

#: Registered actions the loop is not offered. The two import actions belong to
#: the intake protocol runner, which owns the staged batch they read; the
#: procedure trio is the legacy shape the workflow's test capabilities replaced.
UNOFFERED_ACTIONS = frozenset(
    {
        "classify_import_batch",
        "apply_import_batch",
        "create_procedure",
        "edit_procedure",
        "delete_procedure",
        "generate_working_paper",
        # Replaces the whole memorandum with text the loop wrote, from a view
        # of it far smaller than the document. A change to the memorandum is
        # planning.apm_revised, or one exact passage through edit_document_text.
        "edit_apm",
    }
)

#: High-frequency actions advertised as top-level tools with their full input
#: schema on every loop turn. Every other callable action is reached through
#: ``describe_action`` + ``run_action`` so the loop does not pay ~38 CRUD
#: schemas on every model turn.
TOP_LEVEL_ACTIONS = frozenset({"edit_document_text"})

_UNSETTLED_UNIT_STATUSES = frozenset(
    {"failed", "conflict", "blocked", "awaiting_input", "awaiting_confirmation"}
)
_SETTLED_UNIT_STATUSES = frozenset({"succeeded", "skipped"})
#: How many committed refs one stage contributes to an account before the rest
#: are counted rather than named.
MAX_ACCOUNT_REFS = 8


def run_account(child: dict) -> dict:
    """What a finished run actually did, read from its own record.

    The loop's own account of a run is a model's account, and a model that
    asked for three things will describe three things. This reads the ledger
    instead: which capabilities committed units and what those units produced,
    which ran with nothing to do, and what never settled. It is what the
    auditor is told at the end, and — supplied back through ``inspect_run`` and
    ``run_outcomes`` — what the loop has to reconcile its story against.

    A stage with no units is the interesting case and the reason this exists.
    It is not a failure and reads as a success in every status projection: the
    capability had nothing it considered doing, which is exactly the shape of
    "the redraft you asked for did not happen".
    """

    committed: list[dict] = []
    nothing_to_do: list[dict] = []
    for stage in (child.get("workflow") or {}).get("stages") or []:
        units = list(stage.get("units") or [])
        entry = {
            "capability": stage.get("capability"),
            "title": stage.get("title"),
            "status": stage.get("status"),
        }
        if not units:
            nothing_to_do.append(
                {**entry, "reasons": list((stage.get("readiness_before") or {}).get("reasons") or [])}
            )
            continue
        # Skipped is settled but committed nothing, and counting it as work
        # done is the same lie this account exists to prevent.
        done = [unit for unit in units if unit.get("status") == "succeeded"]
        skipped = [unit for unit in units if unit.get("status") == "skipped"]
        if not done:
            if skipped:
                nothing_to_do.append({**entry, "reasons": [f"{len(skipped)} skipped"]})
            continue
        refs = list(
            dict.fromkeys(
                str(ref)
                for unit in done
                for ref in unit.get("result_refs") or []
            )
        )
        committed.append(
            {
                **entry,
                "units": len(done),
                "of": len(units),
                "skipped": len(skipped),
                "refs": refs[:MAX_ACCOUNT_REFS],
                "more_refs": max(0, len(refs) - MAX_ACCOUNT_REFS),
            }
        )
    instruction = narration.instruction_account(child)
    return {
        "run_id": child.get("id"),
        "committed": committed,
        "nothing_to_do": nothing_to_do,
        # Where the auditor's words went in this child, from its manifests, so
        # the loop reconciles "I applied your instructions" against the record.
        **({"instruction": instruction} if instruction else {}),
    }


def account_sentences(accounts: list[dict]) -> list[str]:
    """The deterministic half of a closing message, one line per fact."""

    lines: list[str] = []
    for account in accounts:
        for item in account["committed"]:
            title = str(item.get("title") or narration.humanize(item.get("capability")))
            count = int(item.get("units") or 0)
            lines.append(
                f"{title}: {count} item{'' if count == 1 else 's'} committed"
                + (f" ({', '.join(item['refs'][:3])})" if item.get("refs") else "")
                + "."
            )
        for item in account["nothing_to_do"]:
            title = str(item.get("title") or narration.humanize(item.get("capability")))
            reasons = "; ".join(item.get("reasons") or [])
            lines.append(
                f"{title}: nothing to do, so nothing changed"
                + (f" ({reasons})" if reasons else "")
                + "."
            )
    return lines


class ToolError(WorkspaceError):
    """A tool refusal the loop is meant to read and act on, not die of."""


#: How a kind's id reads in a ref, where it is not an opaque id.
_REF_ID_FORMS = {"table": "<name>", "skill": "<name>"}


def accepted_ref_forms() -> list[str]:
    """Every ref kind some registered outcome accepts, as ``kind:<id>``.

    Derived from the capabilities' ``accepts_refs``, so registering an outcome
    that takes a new kind of ref offers that ref to the loop, and a kind no
    outcome reads is never suggested to it.
    """

    kinds = {
        kind
        for registry in audit_capabilities.REGISTRY_BY_WORKFLOW.values()
        for capability in registry.all()
        for kind in capability.accepts_refs
    }
    return [f"{kind}:{_REF_ID_FORMS.get(kind, '<id>')}" for kind in sorted(kinds)]


def tool_schemas(*, workspace_kind: str = "audit") -> list[dict]:
    """Wire schemas for the loop's own tools, in a stable order."""
    is_plan = str(workspace_kind or "audit") == "audit_plan"

    # No enum on outcome or action names: each list is ~1,100 characters and
    # was sent up to three times on every turn. Names are validated where they
    # are used and a wrong one fails back with the valid set; artifacts' own
    # ``operations`` and ``describe_action()`` say which apply.
    outcome_array = {
        "type": "array",
        "items": {"type": "string"},
        "description": (
            "Registered workflow outcome ids — in an audit_plan workspace, "
            "use ['risk.revised'] to propose top-down drivers and unit score "
            "changes with a before/after review diff."
            if is_plan
            else (
                "Registered workflow outcome ids, all from one workflow — "
                + ", ".join(_OUTCOME_EXAMPLES)
                + " and the rest the artifacts' operations name."
            )
        ),
    }
    target_array = {
        "type": "array",
        "items": {"type": "string"},
        "description": (
            "Typed refs to scope the risk revision: audit_plan:assessment.<year> "
            "and any document:<id> refs to read."
            if is_plan
            else (
                "What to work on, as typed refs: "
                + ", ".join(accepted_ref_forms())
                + ". A skill run names one skill:<name> and the inputs its record's "
                "run_with lists; a gap assessment names its requirement_register:<id>. "
                "Omit for the whole workspace."
            )
        ),
    }
    generation_mode = {
        "type": "string",
        "enum": list(store.GENERATION_MODES),
        "description": (
            "reuse_existing keeps work that is already committed; force redoes "
            "it. Name targets whenever you force."
        ),
    }
    # Read by a plan as well as a run: a revision is blocked until it is told
    # what to change, so a plan previewed without these reported every
    # revision blocked and the loop, told to plan first, stopped there.
    instruction_field = {
        "type": "string",
        "description": (
            "What the auditor wants different this time, in one or two plain "
            "sentences. The workers read it as declared context."
        ),
    }
    from_assessment_field = {
        "type": "string",
        "description": (
            "For planning.rcm_revised or planning.apm_revised: the basis_sha1 "
            "assess_change returned, to apply that assessment's changes."
        ),
    }
    files_field = {
        "type": "array",
        "items": {"type": "string"},
        "description": (
            "Instead of outcomes, the files to bring up to date, by engagement "
            "file id: planning.apm, rcm.default, finding.default, "
            "report.default, requirement_register.<id>, document.<id>. The "
            "plan walks back from each file and stops at what is already "
            "current, however it was made, so an imported matrix is left alone."
        ),
    }
    schemas = [
        _function(
            "run_outcomes",
            (
                "Run risk.revised as a durable child run to propose top-down "
                "drivers and unit score revisions from what changed this year "
                "(or preview with plan_only)."
                if is_plan
                else (
                    "Run outcomes as a durable child run and wait for it, or with "
                    "plan_only preview what a run would schedule and start nothing. The "
                    "registry decides what executes: prerequisites are scheduled, "
                    "satisfied work is reused. A plan lists the stages, how many units "
                    "each would expand into, why each is scheduled (missing, out of "
                    "date, or redone because something it reads is being rewritten), "
                    "what would be reused, and what is blocked. A run returns its "
                    "status, stages, what it committed, and any failed or blocked units."
                )
            ),
            {
                "type": "object",
                "properties": {
                    "plan_only": {
                        "type": "boolean",
                        "description": (
                            "Preview only. Do this before the first real run "
                            "of a request."
                        ),
                    },
                    "requested_outcomes": outcome_array,
                    "target_refs": target_array,
                    "generation_mode": generation_mode,
                    "instruction": instruction_field,
                    **(
                        {}
                        if is_plan
                        else {
                            "include_upstream": {
                                "type": "boolean",
                                "description": (
                                    "With target_refs, a run does only the work about "
                                    "those targets, and lists what else upstream is out "
                                    "of date in left_as_is. True also brings all of that "
                                    "up to date first, across the engagement."
                                ),
                            },
                            "review_each_stage": {
                                "type": "boolean",
                                "description": (
                                    "Ask the auditor before each stage runs. Only has "
                                    "an effect in permission mode."
                                ),
                            },
                            "from_assessment": from_assessment_field,
                            "files": files_field,
                        }
                    ),
                },
            },
        ),
        _function(
            "inspect_run",
            "Read a run: its status, its stages, what it committed, and for "
            "every unit that failed or is blocked, the validator's own errors "
            "and an excerpt of the rejected response.",
            {
                "type": "object",
                "properties": {
                    "run_id": {
                        "type": "string",
                        "description": (
                            "Omit for this request's latest run, else the "
                            "workspace's latest."
                        ),
                    },
                    "unit_id": {
                        "type": "string",
                        "description": "Limit the detail to one unit.",
                    },
                },
            },
        ),
        _function(
            "rerun_units",
            "Run named units of a finished child run again, once, with an "
            "instruction that says what to do differently. Use after "
            "inspect_run, and restate the validator's errors in plain terms.",
            {
                "type": "object",
                "properties": {
                    "run_id": {"type": "string"},
                    "unit_ids": {"type": "array", "items": {"type": "string"}},
                    "instruction": {"type": "string"},
                },
                "required": ["run_id", "unit_ids"],
            },
        ),
    ]
    if not is_plan:
        schemas.append(
            _function(
                "assess_change",
                "Decide what newly supplied documents change for the audit plan. "
                "Reads the documents' analyses against the current memorandum and "
                "matrix and returns an impact ('none', 'apm', 'rcm' or 'both'), a "
                "summary, and where each change belongs. Changes nothing: revising "
                "is a separate run you start after reading this.",
                {
                    "type": "object",
                    "properties": {
                        "document_ids": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "The documents to assess, by id.",
                        },
                        "instruction": {
                            "type": "string",
                            "description": "What the auditor asked you to look for, if anything.",
                        },
                    },
                    "required": ["document_ids"],
                },
            )
        )
    schemas.extend([
        _function(
            "describe_action",
            "Inspect the exact argument schema, target kinds, and risk level "
            "for one or more registered actions before calling run_action. "
            "Omit action_types for a compact list of all callable actions.",
            {
                "type": "object",
                "properties": {
                    "action_types": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "Action names to inspect. Omit to list all callable actions."
                            if is_plan
                            else (
                                "Action names from artifact operations or creating "
                                "actions. Omit to list all callable actions."
                            )
                        ),
                    },
                },
            },
        ),
        _function(
            "run_action",
            "Run one registered action through the action ledger with full "
            "validation and receipts. Call describe_action first whenever you "
            "need an action's exact args schema.",
            {
                "type": "object",
                "properties": {
                    "action_type": {
                        "type": "string",
                        "description": (
                            "Registered action type, as describe_action names it."
                            if is_plan
                            else (
                                "Registered action type, as artifact operations or "
                                "describe_action name it."
                            )
                        ),
                    },
                    **(
                        {}
                        if is_plan
                        else {
                            "target": {
                                "type": "object",
                                "properties": {
                                    "kind": {"type": "string"},
                                    "id": {
                                        "type": "string",
                                        "description": "The artifact's bare id, for example RCM-123.",
                                    },
                                },
                                "required": ["kind", "id"],
                                "description": "Existing artifact this action applies to, when required by the action.",
                            },
                        }
                    ),
                    "args": {
                        "type": "object",
                        "description": "Arguments matching the action's input schema.",
                    },
                },
                "required": ["action_type", "args"],
            },
        ),
        _function(
            "ask_auditor",
            "Ask the auditor one question and wait for the answer. Use only "
            "when the answer changes what you would do next.",
            {
                "type": "object",
                "properties": {
                    "question": {"type": "string"},
                    "options": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Offer choices when the answer is one of a few.",
                    },
                },
                "required": ["question"],
            },
        ),
        _function(
            "update_plan",
            "Keep the auditor's checklist for this request. Send the whole "
            "list each time: a few outcome-level steps (not tool calls), each "
            "pending, in_progress or completed, one in progress at a time. "
            "Use it for work of three or more steps, sent with your first "
            "reads; skip it for a question or one quick step. Runs and actions "
            "you start belong to the step in progress, and that step shows "
            "done only if they committed something, so mark a step in progress "
            "before starting its work.",
            {
                "type": "object",
                "properties": {
                    "steps": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "title": {"type": "string"},
                                "status": {
                                    "type": "string",
                                    "enum": list(execution_plan.MODEL_STATUSES),
                                },
                            },
                            "required": ["title", "status"],
                        },
                    },
                },
                "required": ["steps"],
            },
        ),
        _function(
            "finish",
            "End the request. The summary is what the auditor reads: name what "
            "was produced, what was left, and why.",
            {
                "type": "object",
                "properties": {
                    "summary": {"type": "string"},
                    "suggestions": {
                        "type": "array",
                        "description": "Up to four next steps, as clickable offers.",
                        "items": {
                            "type": "object",
                            "properties": {
                                "label": {"type": "string"},
                                "requested_outcomes": {
                                    "type": "array",
                                    "items": {"type": "string"},
                                },
                                "target_refs": {"type": "array", "items": {"type": "string"}},
                                "message": {"type": "string"},
                            },
                            "required": ["label"],
                        },
                    },
                    "citations": {
                        "type": "array",
                        "description": (
                            "Pages your summary relies on, as buttons that "
                            "open the page. Put [c1], [c2], etc. inline after "
                            "the claims they support, matching the order here. "
                            "The excerpt must be exact text "
                            "from that page, or the citation is dropped."
                        ),
                        "items": {
                            "type": "object",
                            "properties": {
                                "document_id": {"type": "string"},
                                "page": {"type": "integer"},
                                "excerpt": {"type": "string"},
                            },
                            "required": ["document_id", "page", "excerpt"],
                        },
                    },
                    "show_results": {
                        "type": "array",
                        "description": (
                            "Results of query_table or run_python to show, as "
                            "tables or charts the auditor can rerun (code "
                            "included). Only those that answer the question. "
                            "Each is shown under your summary unless the "
                            "summary places it with a fence: ```embed\n"
                            "result: <result_id>\n```. Never draw a chart in text."
                        ),
                        "items": {
                            "type": "object",
                            "properties": {
                                "result_id": {"type": "string"},
                                "title": {"type": "string"},
                                "chart": {
                                    "type": "object",
                                    "description": (
                                        "How to draw it, from the result's own "
                                        "columns. type: hbar (ranked bars with "
                                        "value labels; label adds columns after "
                                        "the value), bar, line or lines (over "
                                        "time), share (parts of a whole), "
                                        "heatmap (x the columns, row the rows), "
                                        "range, strip, bridge, pie, or table. "
                                        "x: the category or date column; y: "
                                        "the measures. Measures on different "
                                        "scales are two charts of one result, "
                                        "not one."
                                    ),
                                    "properties": {
                                        "type": {"type": "string"},
                                        "x": {"type": "string"},
                                        "y": {"type": "array", "items": {"type": "string"}},
                                        "row": {"type": "string"},
                                        "label": {"type": "array", "items": {"type": "string"}},
                                        "flag": {"type": "string"},
                                        "unit": {"type": "string"},
                                        "log": {"type": "boolean"},
                                    },
                                    "required": ["type"],
                                },
                            },
                            "required": ["result_id"],
                        },
                    },
                },
                "required": ["summary"],
            },
        ),
    ])
    return schemas


def _function(name: str, description: str, parameters: dict) -> dict:
    return {
        "type": "function",
        "function": {"name": name, "description": description, "parameters": parameters},
    }


def callable_action_names(*, workspace_kind: str = "audit") -> set[str]:
    """Every registered action the loop may invoke (top-level or via ``run_action``)."""

    return {
        definition.type
        for definition in action_catalog.REGISTRY.for_workspace_kind(workspace_kind)
        if definition.type not in UNOFFERED_ACTIONS
    }


def action_tools(*, workspace_kind: str = "audit") -> list[dict]:
    """Top-level action tool schemas sent on every loop turn.

    Only high-frequency actions in :data:`TOP_LEVEL_ACTIONS` are expanded into
    top-level schemas. All other registered actions (outside
    :data:`UNOFFERED_ACTIONS`) remain reachable on demand via
    ``describe_action`` + ``run_action``, cutting ~38 rarely-used CRUD schemas
    from every prompt while keeping the exact same action ledger, approval
    rules, reconcilers, and receipts.
    """

    schemas = []
    for definition in action_catalog.REGISTRY.for_workspace_kind(workspace_kind):
        if definition.type in UNOFFERED_ACTIONS or definition.type not in TOP_LEVEL_ACTIONS:
            continue
        properties = {
            "args": {
                **definition.input_schema,
                "description": f"Arguments for {definition.type}.",
            }
        }
        required = ["args"]
        if definition.target_kinds:
            properties["target"] = {
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": list(definition.target_kinds)},
                    "id": {
                        "type": "string",
                        "description": "The artifact's bare id, for example RCM-123.",
                    },
                },
                "required": ["kind", "id"],
                "description": "Which existing artifact this applies to.",
            }
            required.append("target")
        schemas.append(
            _function(
                definition.type,
                f"{definition.description} ({definition.risk} action)",
                {"type": "object", "properties": properties, "required": required},
            )
        )
    return schemas


def action_tool_names(*, workspace_kind: str = "audit") -> set[str]:
    return {
        str(schema["function"]["name"]) for schema in action_tools(workspace_kind=workspace_kind)
    }


TOOL_LABELS = {
    "run_outcomes": "Running audit work",
    "inspect_run": "Reading what happened",
    "rerun_units": "Trying the failed work again",
    "assess_change": "Working out what the new evidence changes",
    "describe_action": "Checking available actions",
    "run_action": "Running an action",
    "ask_auditor": "Asking you a question",
    "update_plan": "Updating the plan",
    "finish": "Wrapping up",
}

LOOP_TOOL_NAMES = tuple(TOOL_LABELS)
#: Retired tool names a conversation recorded before they merged, answered so a
#: resumed request carries on: ``plan_outcomes`` is ``run_outcomes`` with
#: ``plan_only``.
_RETIRED_TOOLS = {"plan_outcomes": ("run_outcomes", {"plan_only": True})}
#: The outcomes named in the tool description, to show the id's shape.
_OUTCOME_EXAMPLES = (
    "tests.specified", "fieldwork.executed", "planning.rcm_revised", "skills.ran",
)


class LoopTools:
    """Dispatch for the loop's own tools against one live loop run."""

    def __init__(self, loop: Any):
        self.loop = loop

    # -- helpers ----------------------------------------------------------- #
    @property
    def ws(self) -> Workspace:
        return self.loop.ws

    @property
    def ws_kind(self) -> str:
        loop = getattr(self, "loop", None)
        ws = getattr(loop, "ws", None) if loop is not None else None
        return str(getattr(ws, "kind", "audit") or "audit")

    @property
    def run(self) -> dict:
        return self.loop.run

    def _limit(self, key: str) -> int:
        return int((self.run.get("limits") or {}).get(key) or 0)

    def _used(self, key: str) -> int:
        return int((self.run.get("usage") or {}).get(key) or 0)

    def _charge(self, key: str) -> None:
        usage = self.run.setdefault("usage", {})
        usage[key] = int(usage.get(key) or 0) + 1
        self.loop.save()

    def _readable_run(self, run_id: str) -> dict:
        """Load any command run in this workspace, for reading.

        Reading a run is a read like any other, and a request to review one the
        auditor names — "review run X" — is exactly the case the loop exists
        for. Changing one is narrower: see :meth:`_writable_run`.
        """

        wanted = str(run_id or "").strip()
        if not wanted:
            raise ToolError("Name the run to inspect.")
        try:
            return store.load_run(self.ws, wanted)
        except WorkspaceError as error:
            raise ToolError(str(error)) from error

    def _latest_run_id(self) -> str:
        """This request's latest child, else the workspace's latest other run."""

        children = list(self.run.get("children") or [])
        if children:
            return str(children[-1])
        # Newest first.
        for item in store.list_runs(self.ws):
            if item.get("id") != self.run["id"]:
                return str(item["id"])
        raise ToolError("There is no run to inspect yet.")

    def _writable_run(self, run_id: str) -> dict:
        """Load a run this loop may run part of again.

        Its own children, or a run it was asked to review and has inspected.
        Anything else is somebody else's work, reachable by reading only.
        """

        child = self._readable_run(run_id)
        own = child["id"] in (self.run.get("children") or []) or child["id"] == self.run["id"]
        reviewed = str(child.get("reviewed_by_run_id") or "") == self.run["id"]
        if not own and not reviewed:
            raise ToolError(
                f"Run '{child['id']}' is not one of this request's runs. Inspect "
                "it first if the auditor asked you to review it."
            )
        return child

    # -- tools ------------------------------------------------------------- #
    def _request(self, args: dict, verb: str) -> tuple[list[str], list[str], dict, list[str]]:
        """Outcomes, targets, child context and notes for a plan or a run.

        Named by outcome, or by the files to bring up to date
        (``file_graph.plan``), whose context tells the scheduler to walk back
        from them and stop at what is current.
        """

        outcomes = _string_list(args.get("requested_outcomes"))
        target_refs = _string_list(args.get("target_refs"))
        files = _string_list(args.get("files"))
        context = self._child_context(args)
        notes: list[str] = []
        if files:
            if outcomes:
                raise ToolError("Name outcomes or files, not both.")
            try:
                plan = file_graph.plan(self.ws, files)
            except WorkspaceError as error:
                raise ToolError(str(error)) from error
            notes = list(plan.notes)
            if not plan.outcomes:
                raise ToolError(" ".join(notes) or "Nothing brings these files up to date.")
            outcomes = list(plan.outcomes)
            target_refs = list(dict.fromkeys([*plan.target_refs, *target_refs]))
            context.update(plan.context)
        if not outcomes:
            raise ToolError(
                f"Name at least one registered outcome to {verb}, or the files to "
                "bring up to date."
            )
        # Named targets keep the run to the work about them, unless asked for
        # the whole closure (``workflow.materialize``, ``narrow_upstream``).
        if (
            not files
            and any(ref != WORKSPACE_TARGET for ref in target_refs)
            and not bool(args.get("include_upstream"))
        ):
            context["narrow_upstream"] = True
        return outcomes, target_refs or [WORKSPACE_TARGET], context, notes

    def plan_outcomes(self, args: dict) -> dict:
        outcomes, target_refs, child_context, notes = self._request(args, "plan")
        mode = _generation_mode(args.get("generation_mode"))
        definition_id = _validated_outcomes(outcomes, workspace_kind=self.ws_kind)
        # Previewed under the context the child would run with, not the loop's
        # own: a revision reads its instruction and assessment from there.
        preview = {
            **self.run,
            "context": {
                **(self.run.get("context") or {}),
                **child_context,
            },
        }
        _, scope = routing.resolution_scope(
            self.ws,
            preview,
            {
                "workflow_definition": definition_id,
                "requested_outcomes": outcomes,
                "target_refs": target_refs,
                "generation_mode": mode,
            },
        )
        from .. import doc_tests as doc_test_service

        registry = audit_capabilities.REGISTRY_BY_WORKFLOW[definition_id]
        with doc_test_service.request_cache_scope():
            plan = workflow.materialize(
                registry, self.ws, outcomes, scope, generation_mode=mode
            )
        resolved, stages, reused = plan.resolved, plan.stages, plan.reused
        blocked = []
        for stage in stages:
            readiness = stage.get("readiness_before") or {}
            if str(readiness.get("state") or "") != "blocked":
                continue
            blocked.append(
                {
                    "capability": stage.get("capability"),
                    "reasons": list(readiness.get("reasons") or []),
                    "blocking_on": list(readiness.get("blocking_on") or []),
                }
            )
        return {
            "definition": definition_id,
            **({"requested_outcomes": outcomes, "notes": notes} if args.get("files") else {}),
            "stages": [
                {
                    "capability": stage.get("capability"),
                    "title": stage.get("title"),
                    "units": len(stage.get("units") or []),
                    "readiness_before": stage.get("readiness_before") or {},
                    # Why this stage is in the plan at all. The loop asks
                    # before it commits, and "the matrix is being redrafted
                    # because the memorandum moved" is the answer it needs to
                    # relay rather than a bare list of stages.
                    "scheduled_because": stage.get("scheduled_because"),
                    "scheduled_because_refs": list(
                        stage.get("scheduled_because_refs") or []
                    ),
                }
                for stage in stages
            ],
            "resolved": list(resolved),
            "reused": list(reused),
            "reused_details": list(plan.reused_details),
            "left_as_is": _left_as_is(plan.reused_details),
            "blocked": blocked,
            # A stage that expands no units will run and change nothing. It is
            # not an error and it will report success, so it is named here
            # rather than left to be inferred from a zero.
            "will_do_nothing": [
                stage.get("capability")
                for stage in stages
                if not (stage.get("units") or [])
            ],
            # One model turn per unit is the shape of every generation stage;
            # a stage that spends more says so through its own budget, and the
            # loop only needs the order of magnitude before it commits.
            "estimated_model_turns": sum(len(stage.get("units") or []) for stage in stages),
        }

    @staticmethod
    def _child_context(args: dict) -> dict:
        """The instruction and assessment a child run of these args carries."""

        context: dict = {}
        instruction = str(args.get("instruction") or "").strip()
        if instruction:
            context["instruction"] = instruction
        assessment = str(args.get("from_assessment") or "").strip()
        if assessment:
            context["from_assessment"] = assessment
        return context

    def run_outcomes(self, args: dict) -> dict:
        if bool(args.get("plan_only")):
            return self.plan_outcomes(args)
        outcomes, target_refs, context, notes = self._request(args, "run")
        mode = _generation_mode(args.get("generation_mode"))
        instruction = str(args.get("instruction") or "").strip()
        definition_id = _validated_outcomes(outcomes, workspace_kind=self.ws_kind)
        if self.ws_kind == "audit_plan" and "risk.revised" in outcomes:
            if not any(ref.startswith("document:") for ref in target_refs) and not context.get("document_ids"):
                attached = list((self.run.get("context") or {}).get("document_ids") or [])
                if attached:
                    context["document_ids"] = attached
        self._guard_force(mode, target_refs)
        self._guard_whole_matrix(outcomes, target_refs, context)
        self._guard_child_budget()
        command = {
            "source": "follow_up",
            "text": _child_objective(outcomes, target_refs, instruction),
            "requested_outcomes": outcomes,
            "target_refs": target_refs,
            "generation_mode": mode,
        }
        if bool(args.get("review_each_stage")):
            context["review_each_stage"] = True
        child = self.loop.child_run(command, context)
        return {
            "definition": definition_id,
            **({"notes": notes} if notes else {}),
            **self._run_report(child),
        }

    def inspect_run(self, args: dict) -> dict:
        child = self._readable_run(str(args.get("run_id") or "") or self._latest_run_id())
        only = str(args.get("unit_id") or "").strip() or None
        report = self._run_report(child, unit_id=only)
        self._stamp_reviewed(child)
        return report

    def _stamp_reviewed(self, child: dict) -> None:
        """Record that this request has read that run.

        It is what retires the chat's "review this run" offer, and what lets
        this loop rerun units of a run it did not start.
        """

        if child["id"] == self.run["id"]:
            return
        if str(child.get("reviewed_by_run_id") or "") == self.run["id"]:
            return
        child["reviewed_by_run_id"] = self.run["id"]
        store.save_run(self.ws, child)

    def rerun_units(self, args: dict) -> dict:
        from . import runner

        child = self._writable_run(str(args.get("run_id") or ""))
        wanted = _string_list(args.get("unit_ids"))
        if not wanted:
            raise ToolError("Name the units to run again.")
        instruction = str(args.get("instruction") or "").strip()
        units = {
            unit["id"]: unit
            for stage in (child.get("workflow") or {}).get("stages") or []
            for unit in stage.get("units") or []
        }
        unknown = [unit_id for unit_id in wanted if unit_id not in units]
        if unknown:
            raise ToolError(
                f"Run '{child['id']}' has no unit '{unknown[0]}'. Use the unit "
                "ids inspect_run returned."
            )
        already = [
            unit_id
            for unit_id in wanted
            if any(
                item.get("unit_id") == unit_id
                for item in self.run.get("repairs") or []
            )
        ]
        if already:
            raise ToolError(
                f"Unit '{already[0]}' has already been run again once in this "
                "request. Report what is still wrong instead of trying a third "
                "time."
            )
        self._guard_child_budget()
        refs = list(
            dict.fromkeys(
                ref
                for unit_id in wanted
                for ref in units[unit_id].get("parent_refs") or []
            )
        )
        if not refs:
            raise ToolError(
                "Those units name nothing to narrow the rerun to; run the "
                "outcome again with explicit targets instead."
            )
        command, context = runner.linked_retry_command(
            child, target_refs=refs, instruction=instruction
        )
        repairs = self.run.setdefault("repairs", [])
        for unit_id in wanted:
            repairs.append(
                {"unit_id": unit_id, "from_run_id": child["id"], "at": store.utcnow()}
            )
        self.loop.save()
        rerun = self.loop.child_run(command, context)
        return {"rerun_of": child["id"], "units": wanted, **self._run_report(rerun)}

    def describe_action(self, args: dict) -> dict:
        """Return compact summaries or full definitions for callable actions."""
        from . import action_tools

        known = callable_action_names(workspace_kind=self.ws_kind)
        catalog = action_tools.action_catalog_entries(known)
        wanted = _string_list(args.get("action_types"))
        unknown = [name for name in wanted if name not in known]
        # Names are guessed in batches ("run_data_test, execute_data_test"):
        # refusing the batch for one guess left the real one undescribed.
        described = [name for name in wanted if name in known]
        if unknown and not described:
            raise ToolError(_not_available("Action", unknown[0], known))
        try:
            result = action_tools.describe_action_definitions(catalog, described)
        except WorkspaceError as error:
            raise ToolError(str(error)) from error
        if unknown:
            result = {
                **result,
                "not_available": {
                    name: difflib.get_close_matches(name, sorted(known), n=3, cutoff=0.5)
                    for name in unknown
                },
            }
        return result

    def run_action(self, args: dict) -> dict:
        """Run one callable registered action by name through the action ledger."""

        known = callable_action_names(workspace_kind=self.ws_kind)
        action_type = str(args.get("action_type") or "").strip()
        if not action_type or action_type not in known:
            raise ToolError(_not_available("Action", action_type, known))
        action_args = args.get("args")
        if action_args is not None and not isinstance(action_args, dict):
            raise ToolError("Action args must be a JSON object.")
        definition = action_catalog.REGISTRY.get(action_type)
        raw_target = args.get("target")
        if definition.target_kinds:
            if not isinstance(raw_target, dict):
                raise ToolError(
                    f"Action '{action_type}' requires a target with kind in "
                    f"{list(definition.target_kinds)} and an id."
                )
            kind = str(raw_target.get("kind") or "").strip()
            target_id = str(raw_target.get("id") or raw_target.get("resolved_id") or "").strip()
            if kind not in definition.target_kinds:
                raise ToolError(
                    f"Action '{action_type}' expects target.kind in "
                    f"{list(definition.target_kinds)}, got '{kind}'."
                )
            if not target_id and not raw_target.get("selector"):
                raise ToolError(f"Action '{action_type}' requires target.id.")
        if definition.risk == "destructive":
            self._guard_destructive(action_type)
        return self.run_registered_action(
            action_type,
            {
                "target": raw_target,
                "args": dict(action_args or {}),
            },
        )

    def _guard_destructive(self, action_type: str) -> None:
        """Removing several things is the auditor's to confirm.

        Each destructive action removes one item and is fine alone. Refused a
        whole-matrix revision, the 6d spike's loop drafted a second matrix and
        then deleted the first one's 35 rows one ``delete_rcm_row`` at a time,
        never asking. So a request that has already removed
        ``DESTRUCTIVE_BEFORE_ASKING`` items asks before it removes another.
        """

        removed = sum(
            1
            for item in self.run.get("actions") or []
            if item.get("status") == "succeeded"
            and _action_risk(str(item.get("type") or "")) == "destructive"
        )
        if removed < DESTRUCTIVE_BEFORE_ASKING:
            return
        if self._used("auditor_questions") or (self.run.get("context") or {}).get("force_confirmed"):
            return
        raise ToolError(
            f"This request has already removed {removed} items, and {action_type} "
            "would remove another. Ask the auditor to confirm what should go "
            "before removing more."
        )

    def run_registered_action(self, name: str, args: dict) -> dict:
        """Append one registered action to this run's ledger and drive it.

        Everything an action was subject to under the action engine still
        applies — target resolution, the optimistic precondition, the approval
        interaction in permission mode, the executor's own receipt, the
        reconciler, undo — because this drives the same code. What is gone is
        the model-written DAG in front of it.
        """

        target = args.get("target") if isinstance(args.get("target"), dict) else {}
        proposal = {
            "type": name,
            "args": dict(args.get("args") or {}),
            "target": {
                "kind": str(target.get("kind") or "") or None,
                "resolved_id": str(target.get("id") or target.get("resolved_id") or "") or None,
                "selector": target.get("selector"),
            },
        }
        execution = self.loop.action_execution()
        try:
            created = ledger.append_actions(self.run, [proposal])
        except WorkspaceError as error:
            raise ToolError(str(error)) from error
        action = created[0]
        # When it was asked for, so it belongs to the plan step in progress.
        action["requested_at"] = store.utcnow()
        # Canonicalization runs inside gating, where a refusal settles this
        # action as failed. Running it here first raised out of the tool with
        # the action already in the ledger and still proposed — and the pump
        # retries the first proposed action on every later call.
        self.loop.save()
        execution.drive_actions()
        settled = next(
            (item for item in self.run.get("actions") or [] if item["id"] == action["id"]),
            action,
        )
        return {
            "action_id": settled["id"],
            "type": settled["type"],
            "status": settled["status"],
            "error": settled.get("error"),
            "result_refs": list(settled.get("result_refs") or []),
            "receipt": settled.get("receipt"),
        }

    def assess_change(self, args: dict) -> dict:
        """Ask what new evidence changes, without changing anything.

        The request this whole plan was written around — "I uploaded document
        XX, revise the APM and RCM as appropriate" — split into the two
        decisions it actually contains. This is the first: does anything need to
        change, and where. The second, revising, is a run the loop starts after
        reading the answer, so the judgment and the rewrite are separately
        reviewable and the rewrite can be declined.
        """
        if self.ws_kind != "audit":
            raise ToolError(
                "assess_change is only available in audit engagement workspaces. "
                "Use run_outcomes(['risk.revised']) to propose risk assessment revisions."
            )

        document_ids = _string_list(args.get("document_ids"))
        if not document_ids:
            raise ToolError("Name the documents to assess.")
        instruction = str(args.get("instruction") or "").strip()
        self._guard_child_budget()
        command = {
            "source": "follow_up",
            "text": f"Assess what {len(document_ids)} new document(s) change",
            "requested_outcomes": ["planning.change_assessed"],
            "target_refs": [f"document:{value}" for value in document_ids],
            "generation_mode": "reuse_existing",
        }
        context = {"instruction": instruction} if instruction else {}
        child = self.loop.child_run(command, context)
        report = self._run_report(child)
        basis = planning_delta.basis_sha1(self.ws.reload(), document_ids)
        assessment = planning_delta.load(self.ws.reload(), basis)
        if assessment is None:
            return {**report, "assessment": None}
        revise_next = {
            "none": [],
            "apm": ["planning.apm_revised"],
            "rcm": ["planning.rcm_revised"],
            "both": ["planning.apm_revised", "planning.rcm_revised"],
        }[str(assessment.get("impact") or "none")]
        return {
            **report,
            "assessment": {
                key: assessment.get(key)
                for key in ("impact", "summary", "apm_changes", "rcm_changes")
            },
            # Naming the next move rather than leaving it to be inferred: the
            # revisions that apply this assessment, in order — the matrix reads
            # the memorandum, so a plan that revises both revises it first —
            # and the basis each takes as ``from_assessment``.
            "revise_next": revise_next,
            "basis_sha1": basis,
            # The exact call that applies it, one per revision in order. The
            # basis was returned beside the list and still went unpassed once:
            # a revision planned without it is blocked as having no request.
            "apply_with": [
                {"requested_outcomes": [outcome], "from_assessment": basis}
                for outcome in revise_next
            ],
        }

    def ask_auditor(self, args: dict) -> dict:
        question = str(args.get("question") or "").strip()
        if not question:
            raise ToolError("Ask something specific.")
        options = [value for value in _string_list(args.get("options")) if value]
        asked = self._used("auditor_questions")
        allowed = self._limit("max_auditor_questions")
        if allowed and asked >= allowed:
            raise ToolError(
                f"You have already asked {asked} questions for this request. "
                "Decide with what you have, or finish and say what you need."
            )
        self._charge("auditor_questions")
        answer = self.loop.ask_auditor(question, options)
        return {"question": question, "answer": answer}

    def _shown_results(self, summary: str, requested: object) -> list[dict]:
        """The results a reply shows, each with a chart its columns can draw.

        A wrong column or an id that is not a result is refused back to the
        loop with what it could have named, rather than drawn as an empty
        chart or dropped without a word.
        """

        results = getattr(self.loop, "_results", {}) or {}
        shown: list[dict] = []
        for item in (requested if isinstance(requested, list) else [])[:8]:
            entry = item if isinstance(item, dict) else {"result_id": item}
            result_id = str(entry.get("result_id") or "").strip()
            if not result_id:
                continue
            if result_id not in results:
                raise ToolError(
                    f"'{result_id}' is not a result of this turn. Results: "
                    + (", ".join(results) or "none — compute one with query_table or run_python")
                    + "."
                )
            shown.append({
                "result_id": result_id,
                **({"title": str(entry["title"])[:120]} if entry.get("title") else {}),
                **({"chart": self._chart(results[result_id], entry["chart"])} if entry.get("chart") else {}),
            })
        for fields in chat_results.embeds(summary):
            result_id = fields.get("result") or ""
            if result_id not in results:
                raise ToolError(
                    f"The embed names '{result_id}', which is not a result of this turn. "
                    "Results: " + (", ".join(results) or "none") + "."
                )
            placed = sum(1 for other in chat_results.embeds(summary) if other.get("result") == result_id)
            if sum(1 for entry in shown if entry["result_id"] == result_id) < placed:
                shown.append({"result_id": result_id})
        return shown

    @staticmethod
    def _chart(result: dict, chart: object) -> dict:
        columns = list(((result.get("frame") or {}).get("columns")) or [])
        try:
            return chat_results.chart_spec(chart, columns)
        except ValueError as error:
            raise ToolError(f"{result.get('title') or 'That result'}: {error}") from error

    def update_plan(self, args: dict) -> dict:
        try:
            steps = execution_plan.write_steps(
                self.run, args.get("steps"), now=store.utcnow()
            )
        except (TypeError, ValueError) as error:
            raise ToolError(str(error)) from error
        self.loop.save()
        self.loop.emit("plan_update", {"steps": steps})
        return {"plan": steps}

    def finish(self, args: dict) -> dict:
        summary = str(args.get("summary") or "").strip()
        if not summary:
            raise ToolError("Say what was produced and what was left.")
        open_children = [
            run_id
            for run_id in self.run.get("children") or []
            if store.load_run(self.ws, run_id).get("status")
            not in store.TERMINAL_STATUSES
        ]
        if open_children:
            raise ToolError(
                f"Child run '{open_children[0]}' has not finished. Wait for it "
                "before finishing."
            )
        left = execution_plan.open_steps(self.run)
        plan = self.run.get("agent_plan") or {}
        if left and not plan.get("closeout_checked"):
            # Once: a plan is the model's to revise, and a step it means to
            # leave is a fact to state, not something to be argued out of.
            plan["closeout_checked"] = True
            self.loop.save()
            raise ToolError(
                "Your plan still has steps not completed: "
                + "; ".join(left[:6])
                + ". Finish them, mark them completed with update_plan, or "
                "finish again and say in your summary why each was left."
            )
        suggestions = _suggestions(args.get("suggestions"))
        citations = [
            item for item in (args.get("citations") or [])[:12] if isinstance(item, dict)
        ]
        show_results = self._shown_results(summary, args.get("show_results"))
        self.loop.request_finish(
            summary, suggestions, citations=citations, show_results=show_results,
        )
        return {"finished": True, "summary": summary, "suggestions": suggestions}

    # -- guards ------------------------------------------------------------ #
    def _guard_force(self, mode: str, target_refs: list[str]) -> None:
        """Whole-workspace regeneration stays an explicit human ask."""

        if mode != "force":
            return
        whole = not target_refs or WORKSPACE_TARGET in target_refs
        if not whole:
            return
        if (self.run.get("context") or {}).get("force_confirmed"):
            return
        raise ToolError(
            "Regenerating the whole workspace is not yours to decide. Name the "
            "rows, tests or findings to redo, or ask the auditor to confirm "
            "they want everything redone."
        )

    def _guard_whole_matrix(self, outcomes: list[str], target_refs: list[str], context: dict) -> None:
        """A revision of a whole matrix is the auditor's to confirm.

        ``planning.rcm_revised`` with no rows named decides about every row in
        the matrix, and an instruction to start again retires all of them. It
        is not a forced run, so the force guard never saw it: asked to "throw
        the matrix away", the loop did exactly that, three times out of three.
        Naming the rows, applying an assessment, or having asked the auditor in
        this request lets it through.
        """

        if "planning.rcm_revised" not in outcomes:
            return
        if any(ref.startswith("rcm:") for ref in target_refs):
            return
        if context.get("from_assessment"):
            return
        if self._used("auditor_questions") or (self.run.get("context") or {}).get("force_confirmed"):
            return
        raise ToolError(
            "A matrix revision with no rows named decides about every row, and "
            "can retire all of them. Name the rows (rcm:<id>), or ask the "
            "auditor to confirm the whole matrix is meant and then run it."
        )

    def _guard_child_budget(self) -> None:
        allowed = self._limit("max_child_runs")
        started = len(self.run.get("children") or [])
        if allowed and started >= allowed:
            raise ToolError(
                f"This request has already started {started} runs, which is its "
                "limit. Finish and report what is left."
            )

    # -- reporting --------------------------------------------------------- #
    def _run_report(self, child: dict, *, unit_id: str | None = None) -> dict:
        state = child.get("workflow") or {}
        stages = []
        details = []
        for stage in state.get("stages") or []:
            counts = workflow.stage_counts(stage)
            stages.append(
                {
                    "capability": stage.get("capability"),
                    "title": stage.get("title"),
                    "status": stage.get("status"),
                    "counts": counts,
                }
            )
            for unit in stage.get("units") or []:
                if unit.get("status") not in _UNSETTLED_UNIT_STATUSES:
                    continue
                if unit_id and unit.get("id") != unit_id:
                    continue
                details.append(self._unit_detail(child, stage, unit))
        account = run_account(child)
        return {
            "run_id": child["id"],
            "engine": child.get("engine"),
            "status": child.get("status"),
            # What the run actually committed, and which stages ran with
            # nothing to do. Say nothing in a summary that this contradicts.
            "committed": account["committed"],
            "nothing_to_do": account["nothing_to_do"],
            "error": child.get("error"),
            "requested_outcomes": list(state.get("requested_outcomes") or []),
            "target_refs": list(state.get("target_refs") or []),
            "left_as_is": _left_as_is(state.get("reused_capability_details") or []),
            "next_outcomes": list(state.get("next_outcomes") or []),
            "stages": stages,
            "unsettled_units": details,
            "blockers": [
                {
                    "message": item.get("message"),
                    "severity": item.get("severity"),
                    "unit_ids": item.get("unit_ids") or [item.get("unit_id")],
                }
                for item in narration.blockers(child)
            ],
        }

    def _unit_detail(self, child: dict, stage: dict, unit: dict) -> dict:
        detail = {
            "unit_id": unit.get("id"),
            "capability": stage.get("capability"),
            "title": unit.get("title"),
            "status": unit.get("status"),
            "error": unit.get("error"),
            "parent_refs": list(unit.get("parent_refs") or []),
        }
        rejection = self._rejection(child["id"], str(unit.get("id") or ""))
        if rejection is None:
            return detail
        errors = [str(value) for value in rejection.get("validation_errors") or []]
        detail["validation_errors"] = _clip_list(
            errors, MAX_VALIDATION_ERRORS, MAX_VALIDATION_ERROR_CHARS
        )
        response = str(rejection.get("response") or "")
        if response:
            detail["response_excerpt"] = response[:MAX_RESPONSE_EXCERPT_CHARS]
        return detail

    def _rejection(self, run_id: str, unit_id: str) -> dict | None:
        if not unit_id:
            return None
        try:
            payload = UnitSidecarStore(self.ws, run_id).load_rejection(unit_id)
        except (WorkspaceError, UnitSidecarValidationError):
            return None
        return payload if isinstance(payload, dict) else None


def dispatch(tools: LoopTools, name: str, args: dict) -> dict:
    """Run one loop tool by name, or raise :class:`ToolError` for an unknown."""

    if name in _RETIRED_TOOLS:
        name, extra = _RETIRED_TOOLS[name]
        args = {**(args or {}), **extra}
    if name in LOOP_TOOL_NAMES:
        return getattr(tools, name)(args)
    if name in callable_action_names(workspace_kind=tools.ws_kind):
        return tools.run_registered_action(name, args)
    raise ToolError(f"Unknown tool '{name}'.")


def _left_as_is(details: object) -> list[dict]:
    """Upstream a targeted run did not touch although it is not current.

    Said so the loop can report it rather than imply the engagement is up to
    date, and can request one of these itself where the request needs it.
    """

    return [
        {
            "capability": item.get("capability"),
            "state": item.get("state"),
            "reasons": list(item.get("reasons") or [])[:2],
        }
        for item in details or []
        if isinstance(item, Mapping)
        and item.get("outside_targets")
        and item.get("state") != "satisfied"
    ]


#: How many items one request may remove before it must have asked.
DESTRUCTIVE_BEFORE_ASKING = 3


def _action_risk(action_type: str) -> str:
    try:
        return action_catalog.REGISTRY.get(action_type).risk
    except Exception:  # an action no longer registered removes nothing now
        return ""


def _not_available(kind: str, name: str, known: set[str]) -> str:
    """A wrong name, answered with the nearest right ones and where to look."""

    close = difflib.get_close_matches(name, sorted(known), n=3, cutoff=0.5)
    hint = f" Did you mean {', '.join(close)}?" if close else ""
    where = (
        "describe_action() lists every action."
        if kind == "Action"
        else "Valid outcomes: " + ", ".join(sorted(known)) + "."
    )
    return f"{kind} '{name}' is not available.{hint} {where}"


def _supported_outcomes_for_kind(workspace_kind: str = "audit") -> set[str]:
    from .workflows import risk_assessment as risk_workflow

    is_plan = str(workspace_kind or "audit") == "audit_plan"
    result: set[str] = set()
    for wf_id, registry in audit_capabilities.REGISTRY_BY_WORKFLOW.items():
        if is_plan and wf_id != risk_workflow.WORKFLOW_ID:
            continue
        if not is_plan and wf_id == risk_workflow.WORKFLOW_ID:
            continue
        for capability in registry.all():
            result.add(capability.id)
    return result


def _validated_outcomes(outcomes: list[str], *, workspace_kind: str = "audit") -> str:
    supported = _supported_outcomes_for_kind(workspace_kind)
    unknown = [item for item in outcomes if item not in supported]
    if unknown:
        raise ToolError(_not_available("Outcome", unknown[0], supported))
    return routing.validate_requested_outcomes(outcomes)


def _string_list(value: object) -> list[str]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple)):
        return []
    return [text for item in value if (text := str(item or "").strip())]


def _generation_mode(value: object) -> str:
    mode = str(value or "reuse_existing").strip() or "reuse_existing"
    if mode not in store.GENERATION_MODES:
        raise ToolError(
            "generation_mode must be 'reuse_existing' or 'force'."
        )
    return mode


def _child_objective(
    outcomes: list[str], target_refs: list[str], instruction: str
) -> str:
    """A one-line command text for the child run's own card."""

    titles = ", ".join(narration.humanize(item) for item in outcomes)
    scope = (
        ""
        if target_refs == [WORKSPACE_TARGET]
        else f" for {', '.join(target_refs[:4])}"
    )
    text = f"{titles}{scope}"
    return f"{text}: {instruction}" if instruction else text


def _clip_list(values: list[str], count: int, characters: int) -> list[str]:
    kept: list[str] = []
    spent = 0
    for value in values[:count]:
        if spent >= characters:
            break
        remaining = characters - spent
        kept.append(value[:remaining])
        spent += min(len(value), remaining)
    return kept


def _suggestions(value: object) -> list[dict]:
    """Validate the closing turn's offers; a bad one is dropped, not fatal."""

    if not isinstance(value, (list, tuple)):
        return []
    supported = routing.supported_outcomes()
    kept: list[dict] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        label = str(item.get("label") or "").strip()
        if not label:
            continue
        outcomes = [
            outcome
            for outcome in _string_list(item.get("requested_outcomes"))
            if outcome in supported
        ]
        message = str(item.get("message") or "").strip()
        if outcomes:
            kept.append(
                {
                    "label": label,
                    "requested_outcomes": outcomes,
                    "target_refs": _string_list(item.get("target_refs")),
                }
            )
        elif message:
            kept.append({"label": label, "message": message})
        if len(kept) == 4:
            break
    return kept


def _joined_names(names: list[str]) -> str:
    if len(names) <= 2:
        return " and ".join(names)
    return f"{', '.join(names[:-1])} and {names[-1]}"


def _action_label(action_type: str) -> str:
    """Short human label for one action call — never its multi-sentence model description."""
    words = narration.humanize(action_type)
    if not words:
        return "Running an action"
    return words[:1].upper() + words[1:]


def describe_tool_call(name: str, args: dict) -> str:
    """A short, safe activity label for one tool call."""

    if name == "web_search":
        q = str(args.get("query") or "").strip()
        if q:
            clipped = q if len(q) <= 52 else q[:51] + "…"
            return f"Searching the web: {clipped}"
        return "Searching the web"
    if name == "fetch_webpage":
        u = str(args.get("url") or "").strip()
        if u:
            clipped = u if len(u) <= 56 else u[:55] + "…"
            return f"Reading webpage: {clipped}"
        return "Reading webpage"
    if name == "run_action":
        action_type = str(args.get("action_type") or "").strip()
        if action_type:
            return _action_label(action_type)
    if name == "describe_action":
        wanted = _string_list(args.get("action_types"))
        if wanted:
            # The action's name, not its description: a description is written
            # for the model and runs to hundreds of characters, which put a
            # paragraph of docstring in one step of the trace.
            names = [narration.humanize(action_name) for action_name in wanted[:3]]
            more = len(wanted) - len(names)
            listed = f"{', '.join(names)} and {more} more" if more > 0 else _joined_names(names)
            return f"Checking how to {listed}"
    label = TOOL_LABELS.get(name)
    if name in _RETIRED_TOOLS or (name == "run_outcomes" and args.get("plan_only")):
        label = "Working out what this would run"
    if label is None:
        from .. import mcp_connectors
        from ..assistant_tools import TOOL_LABELS as READ_LABELS

        label = READ_LABELS.get(name) or mcp_connectors.label(name)
    if label is None:
        try:
            action_catalog.REGISTRY.get(name)
            label = _action_label(name)
        except WorkspaceError:
            label = "Working"
    outcomes = _string_list(args.get("requested_outcomes"))
    if outcomes:
        return f"{label}: {', '.join(narration.humanize(item) for item in outcomes[:3])}"
    return label


def new_interaction_id() -> str:
    return f"int_{uuid.uuid4().hex[:12]}"


def json_result(payload: object, limit: int) -> str:
    """Serialize one tool result for the conversation, bounded."""

    text = json.dumps(payload, default=str)
    if len(text) <= limit:
        return text
    return text[:limit] + '… [truncated]"'


__all__ = [
    "LOOP_TOOL_NAMES",
    "TOP_LEVEL_ACTIONS",
    "accepted_ref_forms",
    "action_tools",
    "callable_action_names",
    "LoopTools",
    "ToolError",
    "describe_tool_call",
    "dispatch",
    "json_result",
    "new_interaction_id",
    "tool_schemas",
]
