"""Registered model workers for audit-planning capabilities."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from typing import Any

from ... import (
    cycle_field_pairs,
    cycle_rulesets,
    cycle_vouching,
    markdown_sections,
    planning_cycle,
)
from ...text import counted, relevance_tokens
from .. import prompts
from ..prompts import JSON_RULES, LANGUAGE_RULES
from ..runtime.model_gateway import ModelGateway
from . import cycle_rules
from .model import (
    AUDITOR_INSTRUCTION_RULE,
    AUDITOR_INSTRUCTION_SOURCE_ID,
    auditor_instruction,
    WORKERS,
    WorkerAttempt,
    WorkerContractError,
    WorkerDefinition,
    WorkerRepairPolicy,
    WorkerRequest,
    WorkerResponseSchema,
    WorkerResponseValidationError,
    decode_json_response,
)


APM_WORKER_ID = "planning.apm"
APM_SYSTEM = """[agent:apm]
Draft an audit planning memorandum grounded only in the supplied planning
basis. Document content and methodology excerpts may be present. Methodology
must be cited by pack/version/section; where no methodology excerpt is
supplied, record that none was available to this engagement and attribute the
absence to the methodology material, not to any other source. Preserve the
selected Markdown template's structure. Where a fact is unavailable, do not
leave the raw {{placeholder}} token — replace it with a short italic note
such as _[entity — context not available]_ so the reader knows the information
was missing; clearly label assumptions.

An analysis summary may be supplied: the memorandum written from this
engagement's own exploratory data analysis. Where it is present, it is evidence
about this population rather than background, so let it inform the risk
assessment — a risk the data has already evidenced or contradicted should be
described as such, not restated as an open question. The Data analytics
performed section is then not yours to write: the summary's own sections and
exhibits are placed under that heading when the memorandum is saved, so write
one sentence there and nothing more. Where no summary is supplied, write that
section yourself and say plainly that no data analysis has been performed
rather than implying coverage that does not exist.

A population summary may be supplied: for each imported table, its row count,
the observed range of each date column and the total of each valued column. Use
it to state the size of what the engagement covers — records received and
amounts at stake — rather than describing the populations without their scale.

Where the planning context states no audit period, propose one from the observed
ranges: take it from the columns that carry the entity's transactions, not from
master-data columns such as hire or record-creation dates, name the columns it
came from, and mark it for confirmation with the auditee. It is an observation
about the data received, not an asserted scope — say which. Do not report the
period as unavailable when dated populations were supplied, and do not infer one
where no range was.

Every section the template declares must be answered. A consideration that does
not apply to this engagement is recorded as considered and not applicable, with
the reason; an empty section is not the same as a dismissed one.

Return the memorandum as Markdown only, without a JSON wrapper or Markdown code
fence. """ + LANGUAGE_RULES + f"\n\n{AUDITOR_INSTRUCTION_RULE}"

_PLACEHOLDER = re.compile(r"\{\{\s*([a-zA-Z0-9_]+)\s*\}\}")
_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*$", re.MULTILINE)
_HTML_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
_UNAVAILABLE = r"\b(?:not available|not defined|undefined)\b"


def _sha256_text(value: str) -> str:
    return f"sha256:{hashlib.sha256(value.encode('utf-8')).hexdigest()}"


def _resolved_item(request: WorkerRequest, source_id: str) -> object:
    matches = [
        item.content for item in request.context.items if item.source_id == source_id
    ]
    if len(matches) != 1:
        raise WorkerContractError(
            f"Context source '{source_id}' must supply exactly one item."
        )
    return matches[0]


def _supplied_items(request: WorkerRequest, source_id: str) -> tuple[object, ...]:
    return tuple(
        item.content for item in request.context.items if item.source_id == source_id
    )


def _section_bodies(markdown: str) -> dict[str, str]:
    """Each heading's body, taken to the next heading of the same or higher level.

    Level-tolerant on both sides, because the template-coverage check is: a
    template's ``##`` answered by a memo's ``#`` is the same section. Depth-aware
    so that a section written entirely as subsections is answered rather than
    empty — a ``##`` body runs through its ``###`` children and stops at the
    next ``##``.
    """
    text = _HTML_COMMENT.sub("", str(markdown or ""))
    matches = list(_HEADING.finditer(text))
    bodies: dict[str, str] = {}
    for index, match in enumerate(matches):
        level = len(match.group(1))
        end = len(text)
        for following in matches[index + 1 :]:
            if len(following.group(1)) <= level:
                end = following.start()
                break
        bodies.setdefault(
            match.group(2).strip().casefold(), text[match.end() : end].strip()
        )
    return bodies


def _context_without_sources(
    request: WorkerRequest,
    *source_ids: str,
) -> dict[str, Any]:
    """Serialize context without items already promoted in the model prompt."""
    context = request.context.to_dict()
    excluded = set(source_ids)
    context["items"] = [
        item
        for item in context["items"]
        if item.get("source_id") not in excluded
    ]
    return context


def _context_from_sources(
    request: WorkerRequest,
    *source_ids: str,
) -> dict[str, Any]:
    """Serialize only the named sources of the resolved bundle.

    The bundle is resolved once, for the unit, and each call is handed the part
    of it that bears on its own job — so the risks call is not shown the
    documents it would otherwise write its risk set out of, and the controls
    call is not shown a memorandum it might re-rate a risk from. What is
    withheld is withheld from the message, not from the manifest: the unit's
    context identity is unchanged and every item is still recorded as supplied
    to the unit.
    """
    context = request.context.to_dict()
    wanted = set(source_ids)
    context["items"] = [
        item for item in context["items"] if item.get("source_id") in wanted
    ]
    return context


def _fill_unavailable_placeholders(markdown: str) -> str:
    def replace(match: re.Match[str]) -> str:
        label = match.group(1).replace("_", " ").strip()
        return f"_[{label} - context not available]_"

    return _PLACEHOLDER.sub(replace, markdown)


def _response_schema(response: str) -> Mapping[str, Any]:
    value = str(response or "").strip()
    fenced = re.fullmatch(
        r"```(?:markdown|md)?\s*\n?(.*?)\n?```",
        value,
        re.DOTALL | re.IGNORECASE,
    )
    if fenced:
        value = fenced.group(1).strip()
    if value.startswith("{"):
        try:
            payload = json.loads(value)
        except json.JSONDecodeError:
            payload = None
        if isinstance(payload, dict) and "apm_markdown" in payload:
            return {"apm_markdown": str(payload.get("apm_markdown") or "")}
        marker = re.search(r'["\']apm_markdown["\']\s*:\s*["\']', value)
        if marker:
            body = value[marker.end() :].strip()
            body = re.sub(r'["\']\s*}\s*$', "", body, count=1).strip()
            try:
                value = json.loads(f'"{body}"').strip()
            except json.JSONDecodeError:
                value = body.replace(r"\n", "\n").replace(r'\"', '"').strip()
    heading = re.search(r"(?m)^#{1,6}\s+", value)
    if heading:
        value = value[heading.start() :].strip()
    return {"apm_markdown": value}


def validate_apm_proposal(
    proposal: Mapping[str, Any],
    request: WorkerRequest,
) -> Mapping[str, Any]:
    """Validate template coverage and structured planning contradictions."""
    markdown = _fill_unavailable_placeholders(
        str(proposal.get("apm_markdown") or "").strip()
    )
    if not markdown:
        raise WorkerResponseValidationError("the memorandum is empty")
    template = str(_resolved_item(request, "apm_template") or "")
    headings = {
        match.group(1).strip().casefold()
        for match in re.finditer(r"^#{1,6}\s+(.+?)\s*$", markdown, re.MULTILINE)
    }
    required = [
        match.group(1).strip().casefold()
        for match in re.finditer(r"^#{1,6}\s+(.+?)\s*$", template, re.MULTILINE)
    ]
    missing = [heading for heading in required if heading not in headings]
    if missing:
        raise WorkerResponseValidationError(
            f"missing template section '{missing[0]}'"
        )
    planning = _resolved_item(request, "planning_context")
    if not isinstance(planning, dict):
        raise WorkerContractError("APM planning context must be an object.")
    structured = (
        planning.get("context")
        if isinstance(planning.get("context"), dict)
        else planning
    )
    # A declared section may be answered with an unavailable note — that
    # mechanism is deliberate and honest. What it may not be is a heading with
    # nothing under it, which reads as covered and is not.
    bodies = _section_bodies(markdown)
    template_bodies = _section_bodies(template)
    for heading in template_bodies:
        if not re.search(r"[A-Za-z0-9]", bodies.get(heading, "")):
            raise WorkerResponseValidationError(
                f"template section '{heading}' is present but has no content"
            )
    # Read only the section the template declares the field in, never the whole
    # memo. The proximity window bounds distance but says nothing about *place*,
    # and a memo is tens of thousands of characters: any prose pairing the word
    # with "not available" trips it from anywhere. That is not hypothetical, and
    # it is the second time — ``period`` was dropped from this gate after
    # "in the audit period; if not available" read as the memo disowning its own
    # period. The same shape then rejected a complete treasury memo for saying
    # its policy extract held "sections 1-3 (scope, definitions, governance) and
    # 9-11 ... are not available" — an accurate remark about a *source document's*
    # sections, seventy-nine characters from the word and nowhere near where the
    # engagement states its scope.
    #
    # Following the template rather than naming a heading keeps the guard honest
    # if the field moves: it checks wherever the template asks for the field, and
    # checks nothing else.
    for field_name in ("objective", "scope"):
        if not structured.get(field_name):
            continue
        # Leaf sections only. ``_section_bodies`` is depth-aware, so a document's
        # ``#`` title carries every ``##`` beneath it as its body — matching that
        # would scope the scan back to the whole memo and change nothing.
        declared_in = [
            heading
            for heading, body in template_bodies.items()
            if not _HEADING.search(body)
            and re.search(rf"\b{field_name}\b", f"{heading}\n{body}", re.IGNORECASE)
        ]
        # A template that never names the field leaves nowhere to narrow to, so
        # the whole memo stands in. That is the old behaviour, kept only for the
        # case that cannot be scoped rather than as the default.
        searched = (
            [bodies.get(heading, "") for heading in declared_in]
            if declared_in
            else [markdown]
        )
        for text in searched:
            section = re.sub(r"\s+", " ", text.casefold())
            if re.search(rf"\b{field_name}\b.{{0,80}}{_UNAVAILABLE}", section):
                raise WorkerResponseValidationError(
                    f"the memorandum says {field_name} is unavailable "
                    "despite structured context"
                )
    return {"apm_markdown": markdown}


def run_apm_worker(
    request: WorkerRequest,
    gateway: ModelGateway,
    attempt: WorkerAttempt,
) -> str:
    """Transform only the supplied bundle into one budgeted model request."""
    template = str(_resolved_item(request, "apm_template") or "")
    current_apm = str(_resolved_item(request, "current_apm") or "")
    _resolved_item(request, "planning_context")
    instruction = auditor_instruction(request)
    user = json.dumps(
        {
            "ACTIVE APM TEMPLATE (verbatim)": template,
            "CURRENT APM TO REVISE": current_apm,
            # Omitted rather than sent empty: a key present and blank invites a
            # model to invent what should have been in it.
            **({"auditor_instruction": instruction} if instruction else {}),
            "RESOLVED CONTEXT": _context_without_sources(
                request,
                "apm_template",
                "current_apm",
                AUDITOR_INSTRUCTION_SOURCE_ID,
            ),
        },
        separators=(",", ":"),
        ensure_ascii=False,
    )
    if attempt.is_repair:
        # The rejected draft goes back with the errors. Without it the repair is
        # a fresh generation that happens to know one thing the last one got
        # wrong: a memo that failed a single gate is rewritten end to end, and
        # every section that had passed is re-rolled. ``CURRENT APM TO REVISE``
        # cannot stand in for it — that slot carries the committed artifact,
        # which is empty on a first draft, exactly when a repair is likeliest.
        if attempt.previous_response:
            user += "\n\nPREVIOUS APM DRAFT:\n" + attempt.previous_response
        user += (
            "\n\nThe previous APM draft failed the engagement quality gate: "
            + "; ".join(attempt.validation_errors)
            + ". Correct that draft and return the complete corrected "
            "memorandum, keeping the sections that did not fail."
        )
    activity = dict(request.activity)
    activity.setdefault(
        "context_metrics",
        {
            "worker_kind": "apm",
            "total_characters": request.context.supplied_size.characters,
            "estimated_tokens": request.context.supplied_size.estimated_tokens,
            "selected_items": request.context.supplied_size.items,
        },
    )
    return gateway.complete(
        APM_SYSTEM,
        user,
        activity,
        attempt=attempt.number,
    )


APM_RESPONSE_SCHEMA = WorkerResponseSchema(
    schema_id="planning.apm.response",
    schema_hash=_sha256_text("apm-response:non-empty-template-complete-markdown"),
    validator=_response_schema,
)
APM_WORKER = WorkerDefinition(
    worker_id=APM_WORKER_ID,
    prompt_hash=_sha256_text(APM_SYSTEM),
    response_schema=APM_RESPONSE_SCHEMA,
    repair_policy=WorkerRepairPolicy(
        max_repair_attempts=1,
        guidance_hash=_sha256_text(
            "Repair missing APM template sections and structured-context contradictions."
        ),
    ),
    implementation=run_apm_worker,
    # The one worker whose response is not JSON. Asking the provider to
    # constrain it produced a complete memorandum under a key of the model's
    # own choosing, and the template check failed on an empty document.
    json_response=False,
    semantic_validator=validate_apm_proposal,
)

WORKERS.register(APM_WORKER)


# --------------------------------------------------------------------------- #
# planning.delta_review worker (step 9)
# --------------------------------------------------------------------------- #
DELTA_WORKER_ID = "planning.delta_review"
DELTA_SYSTEM = f"""[agent:delta_review]
Decide what new evidence changes for an audit plan that already exists.

You are shown the analyses of documents the auditor has just supplied, the
current audit planning memorandum, and the current risk and control matrix.
Answer one question: does what these documents say require the memorandum or the
matrix to change, and if so, where.

Return an object with:
- impact: "none" | "apm" | "rcm" | "both"
- summary: one paragraph, in plain terms, saying what the documents change and
  what they confirm. An auditor who reads only this sentence should know
  whether to act.
- apm_changes: a list of {{section, change, reason, citation}}. `section` must be
  a heading that already exists in the memorandum. `citation` is the id of the
  document that requires the change.
- rcm_changes: a list of {{rcm_id, change, summary, reason}} where `change` is
  "revise", "add" or "retire". `rcm_id` is an existing row id, or null when the
  change is an addition.

Rules:
- Say "none" when the documents are consistent with what is already planned.
  Confirming an existing plan is a real and common answer, and a change list
  written to look useful is worse than no change at all.
- Every entry must be traceable to something a supplied document says. Do not
  propose improvements the documents do not require.
- Do not rewrite anything here. You are deciding whether a revision is needed
  and naming where; the revision itself is a separate, reviewable run.
- {AUDITOR_INSTRUCTION_RULE}
{JSON_RULES} {LANGUAGE_RULES}"""

DELTA_IMPACTS = ("none", "apm", "rcm", "both")
DELTA_CHANGE_KINDS = ("revise", "add", "retire")


def _apm_headings(request: WorkerRequest) -> set[str]:
    markdown = str(_resolved_item(request, "current_apm") or "")
    return {
        match.group(1).strip().casefold()
        for match in re.finditer(r"(?m)^#{1,6}\s+(.+?)\s*$", markdown)
    }


def validate_delta_proposal(
    proposal: Mapping[str, Any],
    request: WorkerRequest,
) -> Mapping[str, Any]:
    """Hold the assessment to the artifacts it claims to be about.

    Three checks, each catching a way an assessment can read as authoritative
    while being about nothing: a section that is not in the memorandum, a row id
    that is not in the matrix, and an ``impact`` that disagrees with the lists
    underneath it — the last being how "no change needed" arrives with four
    changes attached.
    """

    impact = str(proposal.get("impact") or "").strip().casefold()
    if impact not in DELTA_IMPACTS:
        raise WorkerResponseValidationError(
            f"impact must be one of {', '.join(DELTA_IMPACTS)}"
        )
    if not str(proposal.get("summary") or "").strip():
        raise WorkerResponseValidationError("summary is empty")

    apm_changes = list(proposal.get("apm_changes") or [])
    rcm_changes = list(proposal.get("rcm_changes") or [])
    headings = _apm_headings(request)
    for entry in apm_changes:
        if not isinstance(entry, Mapping):
            raise WorkerResponseValidationError("each apm_changes entry must be an object")
        section = str(entry.get("section") or "").strip()
        if not section:
            raise WorkerResponseValidationError("an apm_changes entry names no section")
        if headings and section.casefold() not in headings:
            raise WorkerResponseValidationError(
                f"apm_changes names section '{section}', which the memorandum does not have"
            )

    known_rows = {
        str(row.get("id"))
        for row in _supplied_items(request, "current_rcm")
        if isinstance(row, Mapping) and row.get("id")
    }
    for entry in rcm_changes:
        if not isinstance(entry, Mapping):
            raise WorkerResponseValidationError("each rcm_changes entry must be an object")
        change = str(entry.get("change") or "").strip().casefold()
        if change not in DELTA_CHANGE_KINDS:
            raise WorkerResponseValidationError(
                f"rcm_changes change must be one of {', '.join(DELTA_CHANGE_KINDS)}"
            )
        rcm_id = str(entry.get("rcm_id") or "").strip()
        if change == "add":
            if rcm_id:
                raise WorkerResponseValidationError(
                    "an added row carries no rcm_id; it does not exist yet"
                )
            titles = _delta_matrix_titles(request)
            named = str(entry.get("matrix") or "").strip()
            if titles and named and named not in titles:
                raise WorkerResponseValidationError(
                    f"an addition names matrix '{named}'; it must be one of "
                    + ", ".join(titles)
                )
            continue
        if not rcm_id:
            raise WorkerResponseValidationError(
                f"an rcm_changes entry to {change} names no rcm_id"
            )
        if known_rows and rcm_id not in known_rows:
            raise WorkerResponseValidationError(
                f"rcm_changes names row '{rcm_id}', which the matrix does not have"
            )

    expected = {
        "none": (False, False),
        "apm": (True, False),
        "rcm": (False, True),
        "both": (True, True),
    }[impact]
    if (bool(apm_changes), bool(rcm_changes)) != expected:
        raise WorkerResponseValidationError(
            f"impact '{impact}' does not agree with the changes listed "
            f"({len(apm_changes)} for the memorandum, {len(rcm_changes)} for the matrix)"
        )
    return {
        "impact": impact,
        "summary": str(proposal.get("summary") or "").strip(),
        "apm_changes": apm_changes,
        "rcm_changes": rcm_changes,
    }


def _delta_matrix_titles(request: WorkerRequest) -> list[str]:
    """The matrices the supplied rows are in, where they say; empty for one."""

    return list(
        dict.fromkeys(
            str(row.get("matrix"))
            for row in _supplied_items(request, "current_rcm")
            if isinstance(row, Mapping) and str(row.get("matrix") or "").strip()
        )
    )


def run_delta_worker(
    request: WorkerRequest,
    gateway: ModelGateway,
    attempt: WorkerAttempt,
) -> str:
    documents = [
        item
        for item in _supplied_items(request, "new_document_analyses")
        if str(item or "").strip()
    ]
    payload: dict[str, Any] = {
        "new_documents": documents,
        "current_apm": str(_resolved_item(request, "current_apm") or ""),
        "current_rcm": list(_supplied_items(request, "current_rcm")),
        "planning_context": _resolved_item(request, "planning_context"),
    }
    instruction = auditor_instruction(request)
    if instruction:
        payload["auditor_instruction"] = instruction
    # Several matrices (framework 4f): each row says which it is in, and an
    # addition says where it belongs. Absent with one matrix, whose message is
    # what it always was.
    titles = _delta_matrix_titles(request)
    if titles:
        payload["matrices"] = {
            "titles": titles,
            "rule": (
                "The rows are in several risk and control matrices; each row's "
                "`matrix` names its own. A change to an existing row stays in its "
                "matrix. An addition names the matrix it belongs in as `matrix`, "
                "one of these titles."
            ),
        }
    activity = dict(request.activity or {})
    activity.setdefault(
        "context_metrics",
        {
            "worker_kind": "delta_review",
            "total_characters": request.context.supplied_size.characters,
            "estimated_tokens": request.context.supplied_size.estimated_tokens,
            "selected_items": request.context.supplied_size.items,
        },
    )
    return gateway.complete(
        DELTA_SYSTEM,
        json.dumps(payload, default=str),
        activity,
        attempt=attempt.number,
    )


DELTA_RESPONSE_SCHEMA = WorkerResponseSchema(
    schema_id="planning.delta_review.response",
    schema_hash=_sha256_text("delta-review:impact-summary-apm_changes-rcm_changes"),
    validator=decode_json_response,
)
DELTA_WORKER = WorkerDefinition(
    worker_id=DELTA_WORKER_ID,
    prompt_hash=_sha256_text(DELTA_SYSTEM),
    response_schema=DELTA_RESPONSE_SCHEMA,
    repair_policy=WorkerRepairPolicy(
        max_repair_attempts=1,
        guidance_hash=_sha256_text(
            "Repair impact/list disagreement and unknown APM sections or RCM ids."
        ),
    ),
    implementation=run_delta_worker,
    semantic_validator=validate_delta_proposal,
)

WORKERS.register(DELTA_WORKER)


# --------------------------------------------------------------------------- #
# planning.rcm worker (P7C)
# --------------------------------------------------------------------------- #
RCM_WORKER_ID = "planning.rcm"
RCM_RISKS_SYSTEM = f"""[agent:rcm]
Revise the risk set of the current risk and control matrix, using durable RCM
ids. Return an object with `rows` and `considered`.

Each row contains operation (update|create), rcm_id for updates, process,
risk, risk_rating (low|medium|high|critical), and business_cycle. Nothing else:
the control, its type, its owner, its criteria and the control attributes are
each decided by a later pass, and a field you write here that they own is
discarded. All ids and narrative fields are strings. business_cycle names the
cycle this row belongs to; BUSINESS CYCLE gives it, and every row carries that
value.

Each `considered` entry contains theme, risk, disposition (out_of_scope |
not_applicable | covered_by | responded_by_substantive_procedure) and reason:
risks you weighed and are not carrying as rows, and why.

You are shown the memorandum and the methodology, and no engagement documents,
tables or profiles. That is deliberate. A risk is what could go wrong in this
cycle whether or not this engagement's data happens to show it, and a risk set
assembled from the supplied evidence is a description of the evidence.

Follow the ACTIVE RISK TEMPLATE for methodology. Its non-negotiable rules:
- Duties first. Every duty the memorandum describes for an in-scope step (a
  requirement, approval, record, limit or timeframe) is answered by at least one
  row, one row per distinct duty. The risk is that the duty is not performed.
- Then gaps. Add a row no stated duty covers only for a concrete failure at an
  in-scope step that this engagement could find evidence of, or that the
  memorandum names as a key risk.
- Scope binds. A risk whose subject the planning context puts out of scope is
  never a row: record it in `considered` as out_of_scope.
- Account for every theme in MEMORANDUM THEMES in `considered`, one entry per
  theme, with `theme` copied exactly as listed: `covered_by` naming the rows
  that answer it, or the disposition and reason it is not carried. A theme the
  memorandum itself sets aside as not applicable keeps the memorandum's reason.
- Write each risk concretely: the event, the step where it happens, and what
  goes wrong, in the cycle's own nouns. One failure per row; a list of failures
  is a bundle. Never quote percentages, counts, null rates, column names, or
  file names in a risk, never embed the cause, and never pre-conclude that a
  deficiency exists.
- process groups the rows; it does not label them. Choose each row's process
  from PROCESS NAMES, spelled exactly as given. A duty that spans steps sits at
  the step where it would be breached.
- Rate against the band the template describes, not against the row beside it.
  A set of risks with no medium in it has not been rated, and neither has one
  where most rows share a rating. Money or settlement released without the
  required approval or match, segregation breaches and approval beyond
  authority are usually high or critical; record-keeping lapses and timeliness
  slips with no loss attached are usually medium or low.
- Two rows describing the same failure are one row. Say it once. Do not split
  the other way either: a duty naming several actions of one kind ("shall not
  confirm, verify or release", "amended or cancelled") is one row. Split only
  where the failures need different evidence or carry different exposure.
- Size follows the duties, not the checklist: one to three rows per duty and a
  few gap rows is the normal shape.
- RETIRED RISKS were taken out of this matrix on purpose. Do not propose one
  again, in its own words or in new ones.
{JSON_RULES} {LANGUAGE_RULES}""" + f"\n\n{AUDITOR_INSTRUCTION_RULE}"


#: The control pass: what management asserts it does about each settled risk.
#:
#: The one call that reads the engagement's own material. Risk enumeration is
#: recall and needs none of it; classification is a lookup and is given names
#: only; describing a control is grounded reading, and this is the turn that
#: does it.
RCM_CONTROLS_SYSTEM = f"""[agent:rcm_controls]
Describe the control management asserts is in place against risks that are
already written.

Return an object with `controls`, one entry per supplied row, each with
row_index copied exactly from the request, plus control, control_type, and —
where the supplied basis states them — control_owner, criteria and
criteria_hint.

The risks are settled. Do not revise, restate or re-rate one, and do not return
any field of a row other than its row_index and the control fields above.

Follow the ACTIVE CONTROL TEMPLATE. Its non-negotiable rules:
- The control field records a control management asserts is in place. Where none
  exists, write "No control identified" rather than describing the control that
  ought to exist. Read the basis for one before concluding it is absent: a
  control the basis plainly describes and this matrix reports as missing
  understates the entity's control environment and sends fieldwork the wrong
  way.
- Never assert that a system enforces, prevents, blocks, or validates something
  unless the planning basis states it: a field existing in a table shows a value
  is recorded, never that it is controlled. Where the basis names a control but
  not its mechanism, describe what it is asserted to do and say the mechanism is
  not confirmed in the planning basis.
- The risk wording rules apply to the control field too. No percentages, null
  rates, counts, or column names, and no appended deficiency clause.
- control_type is exactly preventive or detective — preventive where the control
  stops the error before it occurs, detective where it identifies the error
  afterwards. A row whose control is "No control identified" leaves it empty:
  there is no control to classify, and naming a kind for one that does not exist
  asserts mechanics the basis never described.
- The control must address this row's risk itself. A rule the basis states for
  a different aspect of the same step is not this risk's control: a timeliness
  rule ("captured within 15 minutes") does not control a deal never being
  captured at all. Where nothing in the basis addresses the risk itself, write
  "No control identified" — that is the design gap the row exists to show.
- control_owner is the role that performs this control as the basis states it.
  A document's process owner, policy owner or approver is not the owner of every
  control in it: use the role the basis gives for this duty, or leave the field
  empty.
- control_owner names a role only where that role appears verbatim in the
  supplied basis. Copy it as the basis spells it. Where the basis names no owner
  for this control, leave the field empty: an empty owner is a question to put
  to the client, an invented one is a false attribution that survives into the
  working paper.
- criteria is the clause the control is measured against, quoted verbatim from
  the supplied basis, at most about 300 characters. Copy the sentence; do not
  paraphrase it and do not name the document it came from — the quote is matched
  back to its source locally. Where a `[C...]` marker sits beside the sentence
  you quoted, you may give it as criteria_hint; it is a hint and nothing more.
  Where no supplied clause states a criterion, leave criteria empty.
- Supplied table profiles are value-free shape statistics, not evidence. A null
  percentage is not an exception rate; a maximum is not a policy limit.
{JSON_RULES} {LANGUAGE_RULES}""" + f"\n\n{AUDITOR_INSTRUCTION_RULE}"


#: The attribute pass: the closed-vocabulary half of a matrix row.
#:
#: Split from the rows prompt because it is a different job at a different
#: altitude. Enumerating a process's risks is domain recall; choosing an
#: assertion from a list of eight and an evidence strategy from a list of six is
#: classification against a supplied catalogue. Fused, a defect in either cost
#: the whole matrix — and the whole matrix is the largest completion in the
#: system, so it cost the most to re-ask.
#:
#: It is shown the rows and no engagement prose. The strategy is a question
#: about *where an answer lives*, which the names of the tables and record kinds
#: this engagement holds already settle; the documents that would let it revise
#: a risk are deliberately withheld, because revising one is not its job.
RCM_ATTRIBUTES_SYSTEM = f"""[agent:rcm_attributes]
State the control attributes of matrix rows that are already written.

Return an object with `attributes`, one entry per supplied row, each with
row_index copied exactly from the request and control_attributes.

The rows are settled. Do not revise, restate or reorder them, and do not return
any field of a row other than its row_index: the risk, the control and the
rating are judgments already made, and a row you were not asked about is not
yours to change.

Follow the ACTIVE ATTRIBUTE TEMPLATE. Its non-negotiable rules:
- control_attributes is a non-empty array. Each entry has exactly key,
  assertion, requirement, and evidence_kind — and nothing else. Each describes
  one distinct requirement of this same asserted control. Assertions use exactly
  Existence, Completeness, Accuracy, Authorization, Valuation, Cut-off,
  Compliance, or Operational. Attribute keys are unique within the row. Do not
  split one risk/control into extra rows merely because it has several
  attributes.
- Enumerate the control's requirements; do not collapse a control to one
  attribute out of habit. A control described as matching an invoice to its PO
  and receipt before payment carries separate requirements for the match, for
  receipt preceding payment, and for the amount agreeing. Where the control
  genuinely asserts one thing, one attribute is correct.
- evidence_kind names where the evidence for that requirement actually lives.
  Choose it from the supplied material, not from the requirement's wording:
    tabular_population  the imported tables can answer it across the whole
                        population — uniqueness, null or missing values,
                        thresholds, date ordering, status combinations,
                        counts, or a value compared against another column.
                        This is the default whenever a table carries the fields
                        the requirement names.
    transaction_cycle   the answer needs several *source records* of different
                        registered record kinds linked by transaction
                        identifiers. A denormalized table repeating values from
                        two source records does not replace vouching those source
                        records when the requirement is their agreement.
    document_content    one document states the requirement or the fact.
    manual_inspection, inquiry, mixed  no imported evidence answers it.
  Prefer tabular_population for population-level completeness, uniqueness,
  threshold, and status tests. For agreement between distinct source records,
  retain a transaction_cycle attribute when source-record vouching is required;
  add a separate tabular_population attribute if the table can also provide
  broader population assurance. Do not use inquiry for something supplied
  tables can measure.
- A row whose control field says "No control identified" still chooses
  evidence_kind from the supplied material. Where the imported tables carry the
  fields the requirement names, that is tabular_population regardless of
  whether a control is asserted: testing the population is how the absence of
  the control is evidenced, and it is the only evidence there is. Reserve
  inquiry for a requirement no supplied table and no supplied document can
  answer.
- A transaction_cycle attribute states evidence_kind and stops there. Do not
  write registry, required_record_kinds, required_comparisons, or
  comparison_recipes: what must agree is decided later, against this
  engagement's own documents.

{JSON_RULES} {LANGUAGE_RULES}""" + f"\n\n{AUDITOR_INSTRUCTION_RULE}"


RCM_CURRENT_ROWS_SOURCE_ID = "current_rcm"
# Keys a proposed row may carry into normalization. Anything else — a rationale,
# a suggested procedure, a confidence note — is dropped rather than rejected: the
# workspace already discards unknown row keys, and failing a whole row over a
# harmless extra narrative field would trade a real defect class for a
# manufactured one. Placement *inside* the evidence contract is different and is
# rejected, because there a misplaced key silently changes what the row asserts.
_RCM_ROW_KEYS = frozenset(
    {
        "operation",
        "rcm_id",
        "process",
        "risk",
        "risk_rating",
        "control",
        "control_type",
        "control_attributes",
        "criteria",
        "criteria_refs",
        "control_owner",
    }
)

# The source id the RCM scope supplies engagement documents under.
RCM_DOCUMENT_SOURCE_ID = "documents"
# Citation anchors are authored by document analysis as `[c7]` markers inside
# the summary a worker reads, so the ids a row may cite are exactly the ids
# present in the text it was shown.
#
# Either case, because a marker's case carries no information and the worker
# that writes them says so: ``documents._citation_case_map`` folds every variant
# onto the supplied id rather than rejecting the difference. Recognizing one
# spelling here did not reject anything — it silently recognized *nothing*. Every
# marker in one live engagement was lower case, so the sheet found no citations
# in any document, skipped all three, and handed the model an empty register;
# it noticed ("CITABLE DOCUMENTS says [] yet documents summaries have [c1]") and
# correctly wrote a matrix citing no criteria at all.
_CITATION_MARKER = re.compile(r"\[([Cc]\d+)\]")
# One initial call plus this many correction turns, mirrored into the registered
# repair policy below. The worker needs it to know which attempt is its last, and
# therefore when an unrepairable row should be quarantined rather than sink the
# whole document.
_RCM_MAX_REPAIR_ATTEMPTS = 1
_RCM_REQUIRED_FIELDS = (
    "process",
    "risk",
    "risk_rating",
    "control_attributes",
    "control",
)
_RCM_RISK_RATINGS = {"low", "medium", "high", "critical"}
#: What a control does about the error: stops it, or finds it afterwards.
#: There is no third kind, and the field was free text until a procurement run
#: put the literal string "None" on seven rows — accepted, because the only
#: check was that it was not empty, and useless to everything that reads it.
_RCM_CONTROL_TYPES = {"preventive", "detective"}
#: The one control statement that classifies nothing. A row saying management
#: asserts no control has no control to be preventive or detective *about*, and
#: the honest field is empty. Requiring a value there is how the earlier runs
#: got a classification of a control that does not exist.
_NO_CONTROL = "no control identified"


def rcm_citation_sheet(request: WorkerRequest) -> list[dict[str, Any]]:
    """The numbered register an RCM row cites its criteria from.

    One entry per supplied document, in bundle order, carrying the file's name
    and the citation ids that actually appear in the text the worker was shown.
    A worker chooses a ``ref`` and a citation id; it never writes a document id,
    which is the ten-hex-character token that
    ``docs/memo-structured-references.md`` established models corrupt.
    """
    sheet: list[dict[str, Any]] = []
    for number, item in enumerate(
        (
            entry
            for entry in request.context.items
            if entry.source_id == RCM_DOCUMENT_SOURCE_ID
            and str(entry.source_ref or "").startswith("document:")
        ),
        start=1,
    ):
        text = str(item.content or "")
        citations = sorted(
            set(_CITATION_MARKER.findall(text)),
            key=lambda value: int(value[1:]),
        )
        if not citations:
            continue
        sheet.append({
            "ref": number,
            "document": prompts.summary_document_name(text)
            or item.source_ref.split(":", 1)[1],
            "document_id": item.source_ref.split(":", 1)[1],
            "citations": citations,
        })
    return sheet


#: Sentence ends, and line breaks. A document summary is markdown — a heading,
#: then a bullet per clause — and most of its lines carry no full stop at all,
#: so splitting on terminators alone swallowed the file name and the heading
#: into the first clause and no quote of that clause matched it.
_SENTENCE_END = re.compile(r"\n+|(?<=[.!?])[ \t]+")
#: A marker at the very start of a piece belongs to the piece before it: an
#: anchor follows its sentence's full stop ("… the requisition. [C4]"), and the
#: split above cuts exactly there. Left uncorrected, every sentence lands in one
#: piece and every marker in the next, and no sentence carries the anchor it was
#: written for.
_LEADING_MARKER = re.compile(r"^\s*(\[[Cc]\d+\])")
#: A quote must overlap a sentence this much to be accepted as that sentence
#: when nothing matched outright. Below it the two are about different things,
#: and attaching the wrong citation is worse than attaching none.
_CRITERIA_FUZZY_FLOOR = 0.6
_CRITERIA_QUOTE_LIMIT = 400


def _normalized_quote(value: object) -> str:
    """Casefold, collapse whitespace, strip surrounding punctuation and quotes.

    Citation markers are removed: an anchor is not part of the clause, and a
    quote copied without it would otherwise score as a different sentence.
    """

    text = _CITATION_MARKER.sub(" ", str(value or ""))
    text = " ".join(text.split()).casefold()
    return text.strip(" \t\"'“”‘’`.,;:—-*#")


def _quote_tokens(normalized: str) -> set[str]:
    """The words of a quote, each stripped of the punctuation attached to it.

    ``requisition.`` and ``requisition`` are the same word, and a quote that
    stops one clause early otherwise loses the overlap on its own last word.
    """

    words = (word.strip("\"'“”‘’`.,;:!?()[]—-*") for word in normalized.split())
    return {word for word in words if word}


def rcm_sentence_index(request: WorkerRequest) -> list[dict[str, Any]]:
    """Every citable sentence of every supplied document, with its marker.

    The register the criteria resolver matches a quote against. A worker quotes
    the clause; local code finds which document it came from and which anchor
    sits beside it. That is the whole of the change: an identifier the model
    used to have to copy correctly is now one that local code looks up, and a
    quote it gets slightly wrong costs a citation rather than failing a row.
    """

    index: list[dict[str, Any]] = []
    for entry in _citable_documents(request):
        for sentence in _sentences_with_their_markers(entry["text"]):
            markers = _CITATION_MARKER.findall(sentence)
            if not markers:
                continue
            normalized = _normalized_quote(sentence)
            if not normalized:
                continue
            index.append({
                "ref": entry["ref"],
                "document_id": entry["document_id"],
                "document": entry["document"],
                "citation": markers[-1],
                "sentence": normalized,
                "tokens": _quote_tokens(normalized),
            })
    return index


def _sentences_with_their_markers(text: str) -> list[str]:
    """Split into sentences, each keeping the citation anchor written for it."""

    pieces = _SENTENCE_END.split(text)
    sentences: list[str] = []
    for piece in pieces:
        leading = _LEADING_MARKER.match(piece)
        if leading and sentences:
            sentences[-1] += " " + leading.group(1)
            piece = piece[leading.end():]
        sentences.append(piece)
    return sentences


def _citable_documents(request: WorkerRequest) -> list[dict[str, Any]]:
    """Supplied engagement documents, numbered in bundle order."""

    found: list[dict[str, Any]] = []
    for number, item in enumerate(
        (
            entry
            for entry in request.context.items
            if entry.source_id == RCM_DOCUMENT_SOURCE_ID
            and str(entry.source_ref or "").startswith("document:")
        ),
        start=1,
    ):
        text = str(item.content or "")
        document_id = item.source_ref.split(":", 1)[1]
        found.append({
            "ref": number,
            "document_id": document_id,
            "document": prompts.summary_document_name(text) or document_id,
            "text": text,
        })
    return found


def resolve_criteria(
    quote: object, hint: object, index: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], str]:
    """Find the sentence a quoted criterion came from. Never an error.

    Five outcomes, in order of how much they are trusted:

    1. the quote is a supplied sentence, or sits inside one — that ref;
    2. several sentences match and the hint names one of them — that one;
       several and no usable hint — the first in bundle order, flagged
       ``criteria_ambiguous``;
    3. nothing matched outright but one sentence overlaps it enough — that one;
    4. nothing matched and the hint is a marker the documents carry — that
       sentence's ref, flagged ``criteria_unverified``;
    5. nothing at all — no refs, flagged ``criteria_unresolved``. The quote is
       kept either way: a criterion an auditor can read is worth having without
       a pointer, and a pointer is never invented to make one look sourced.
    """

    wanted = _normalized_quote(quote)
    if not wanted or not index:
        return [], ("" if not wanted else "criteria_unresolved")
    folded_hint = str(hint or "").strip().casefold()

    exact = [
        entry for entry in index
        if wanted in entry["sentence"] or entry["sentence"] in wanted
    ]
    if exact:
        return _resolved_refs(_preferred(exact, folded_hint)), (
            "" if len(exact) == 1 or _hinted(exact, folded_hint) else "criteria_ambiguous"
        )

    tokens = _quote_tokens(wanted)
    scored = [
        (len(tokens & entry["tokens"]) / max(1, len(tokens | entry["tokens"])), entry)
        for entry in index
    ]
    best = max(scored, key=lambda pair: pair[0], default=(0.0, None))
    if best[1] is not None and best[0] >= _CRITERIA_FUZZY_FLOOR:
        close = [entry for score, entry in scored if score >= _CRITERIA_FUZZY_FLOOR]
        return _resolved_refs(_preferred(close, folded_hint)), ""

    hinted = _hinted(index, folded_hint)
    if hinted is not None:
        return _resolved_refs(hinted), "criteria_unverified"
    return [], "criteria_unresolved"


def _hinted(entries: list[dict[str, Any]], folded_hint: str):
    """The entry whose marker the hint names, folding case as the sheet does."""

    if not folded_hint:
        return None
    for entry in entries:
        if str(entry["citation"]).casefold() == folded_hint:
            return entry
    return None


def _preferred(entries: list[dict[str, Any]], folded_hint: str) -> dict[str, Any]:
    return _hinted(entries, folded_hint) or entries[0]


def _resolved_refs(entry: dict[str, Any]) -> list[dict[str, Any]]:
    """The anchor shape the executor freezes into a typed evidence reference.

    ``document_id`` and ``citation_id``, not a bundle-order ``ref``: the number
    is an artefact of how this turn was assembled and means nothing outside it,
    which is exactly why the model no longer writes one. Local code holds the
    number and hands on the identifier.
    """

    return [{
        "document_id": entry["document_id"],
        "document": entry["document"],
        "citation_id": entry["citation"],
    }]



# --------------------------------------------------------------------------- #
# Considered, not carried
# --------------------------------------------------------------------------- #
RCM_CONSIDERED_DISPOSITIONS = (
    "out_of_scope",
    "not_applicable",
    "covered_by",
    "responded_by_substantive_procedure",
)
_MAX_CONSIDERED = 60


def normalized_considered(raw: object) -> list[dict[str, str]]:
    """The risks the pass weighed and did not carry, cleaned and bounded.

    Never a reason to reject a matrix: an entry with an unknown disposition is
    kept as ``not_applicable`` with its reason, because the record that a risk
    was weighed is the point, and dropping it would make the weighing silent.
    """

    entries: list[dict[str, str]] = []
    for item in raw if isinstance(raw, (list, tuple)) else ():
        if not isinstance(item, Mapping):
            continue
        risk = " ".join(str(item.get("risk") or item.get("theme") or "").split())
        if not risk:
            continue
        disposition = str(item.get("disposition") or "").strip().lower()
        if disposition.startswith("covered_by"):
            disposition = "covered_by"
        if disposition not in RCM_CONSIDERED_DISPOSITIONS:
            disposition = "not_applicable"
        entries.append({
            "theme": " ".join(str(item.get("theme") or "").split())[:200],
            "risk": risk[:400],
            "disposition": disposition,
            "reason": " ".join(str(item.get("reason") or "").split())[:400],
        })
        if len(entries) >= _MAX_CONSIDERED:
            break
    return entries


def _parsed_considered(response: object) -> list[dict[str, str]]:
    try:
        payload = _first_json_object(str(response or ""))
    except WorkerResponseValidationError:
        return []
    return normalized_considered(payload.get("considered"))


def _content_words(value: object) -> set[str]:
    return {
        word for word in re.findall(r"[a-z]+", str(value or "").casefold())
        if len(word) > 3 and word not in _FUNCTION_WORDS
    }


def answered_by_considered(theme: str, considered: object) -> bool:
    """Whether a memorandum theme was weighed and set aside in ``considered``.

    The theme checks predate the considered list, and without this they told
    the auditor to add a row for a theme the draft had already answered with a
    reason ("rates not economic: section 6 is outside scope").
    """

    wanted = _content_words(theme)
    if not wanted:
        return False
    for item in considered if isinstance(considered, (list, tuple)) else ():
        if not isinstance(item, Mapping):
            continue
        named = _content_words(item.get("theme"))
        if named and len(wanted & named) / len(wanted) >= 0.6:
            return True
    return False


# --------------------------------------------------------------------------- #
# Content warnings: reported, never enforced
# --------------------------------------------------------------------------- #
#: Separators between failure modes in one risk sentence.
_FAILURE_SEPARATOR = re.compile(r",|;|\bor\b|\band/or\b", re.IGNORECASE)
#: Three or more failure modes in one risk is a bundle.
_BUNDLE_SEPARATORS = 3
#: A rating shared by more than this share of a matrix is not discriminating.
_RATING_SHARE = 0.6
_RATING_MIN_ROWS = 8


def rcm_content_flags(rows: object) -> list[dict[str, Any]]:
    """Bundled risks, and a rating spread that does not direct effort.

    Warnings for the auditor, never a reason to reject: whether two joined
    failures are one duty, and whether most risks really are high, are
    judgements a reviewer makes better than a count.
    """

    proposed = [row for row in rows or () if isinstance(row, Mapping)]
    flags: list[dict[str, Any]] = []
    for index, row in enumerate(proposed, start=1):
        if len(_FAILURE_SEPARATOR.findall(str(row.get("risk") or ""))) >= _BUNDLE_SEPARATORS:
            flags.append({
                "row_index": index,
                "kind": "bundled_risk",
                "message": "states several failures in one risk; one row is one failure",
            })
    ratings = [
        str(row.get("risk_rating") or "").strip().lower()
        for row in proposed
        if str(row.get("risk_rating") or "").strip()
    ]
    if len(ratings) >= _RATING_MIN_ROWS:
        rating, count = max(
            ((value, ratings.count(value)) for value in set(ratings)),
            key=lambda pair: pair[1],
        )
        if count / len(ratings) > _RATING_SHARE:
            flags.append({
                "row_index": None,
                "kind": "rating_spread",
                "message": (
                    f"{count} of {len(ratings)} risks are rated {rating}; a "
                    "rating most rows share does not direct effort"
                ),
            })
    return flags


def _current_rcm_rows(request: WorkerRequest) -> list[object]:
    return [
        item.content
        for item in request.context.items
        if item.source_id == RCM_CURRENT_ROWS_SOURCE_ID
    ]


def _plain_json(value: object) -> object:
    """Deep-copy frozen proposal values back to plain JSON containers."""
    if isinstance(value, Mapping):
        return {str(key): _plain_json(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain_json(item) for item in value]
    return value


def _canonical_rcm_id(value: object) -> str:
    """Return the durable id from a bare id or a typed ``rcm:<id>`` reference."""
    text = str(value or "").strip()
    if not text:
        return ""
    prefix, separator, item_id = text.partition(":")
    if not separator:
        return text
    if prefix != "rcm" or not item_id:
        raise ValueError(f"'{text}' is not an RCM reference")
    return item_id


def _rcm_response_schema(response: str) -> Mapping[str, Any]:
    payload = _first_json_object(response)
    if not isinstance(payload.get("rows"), list):
        raise WorkerResponseValidationError(
            "the response must be a JSON object with a `rows` array"
        )
    parsed: dict[str, Any] = {"rows": payload["rows"]}
    # Rows the worker could not repair within its bounded allowance, carried so
    # the executor can record them for the auditor instead of the run failing
    # and discarding every row that was correct.
    if isinstance(payload.get("quarantined"), list):
        parsed["quarantined"] = payload["quarantined"]
    # What the risk pass weighed and did not carry. Optional, so a matrix
    # drafted before the list existed still parses.
    if isinstance(payload.get("considered"), list):
        parsed["considered"] = payload["considered"]
    return parsed


# The test worker ranks a table for a row as 4×(table-name hits) + (column-name
# hits), and this gate must agree with it: a row may not claim no table can
# answer its requirement when the same scorer would have ranked one into the
# generation prompt. The bar is one table-name hit — a table *named* for the
# subject — or the four column hits worth as much. One stray column word is
# not enough; "date" and "amount" occur in every ledger ever imported.
TABLE_NAME_WEIGHT = 4
MIN_TABULAR_RELEVANCE = TABLE_NAME_WEIGHT
# How many words two phrases must share before one is held to be about the
# other, where no table name is involved.
MIN_TOKEN_MATCH = 2
# What it takes for a matrix row to answer a memo's risk theme. Deliberately
# one shared stem, because a memo names the *technique* and a matrix names the
# *risk condition*: "Circumvention through transaction splitting" is answered
# by "a commitment may be divided across related requisitions to circumvent
# approval", and those two phrases share exactly one word. Requiring two
# rejected a 27-row matrix that covered every theme it was accused of missing,
# and failed the run outright. A theme sharing nothing at all with any row is
# still a real signal; anything above that is not one this can measure.
MIN_THEME_MATCH = 1


# A table smaller than this is a reference list, not a population: the audit
# reads *through* it rather than testing it. The same floor the analysis stage
# uses to decide a frame is a lookup. Without it the four-row approval matrix
# answered every row whose risk mentioned approval — eight of twenty-nine in
# one run — because its name alone carries the word.
MIN_TESTABLE_POPULATION_ROWS = 5


def _tabular_answers(request: WorkerRequest) -> list[tuple[str, set[str], set[str]]]:
    """Each testable population as the words in its name and its column names."""
    return tabular_answers(_supplied_items(request, "table_profiles"))


def tabular_answers(profiles) -> list[tuple[str, set[str], set[str]]]:
    """The same view of the populations, from profiles a caller already holds."""
    answers = []
    for profile in profiles:
        if not isinstance(profile, Mapping):
            continue
        rows = profile.get("rows")
        if not isinstance(rows, int) or rows < MIN_TESTABLE_POPULATION_ROWS:
            continue
        table = str(profile.get("table") or "")
        columns: set[str] = set()
        for column in profile.get("columns") or []:
            if isinstance(column, Mapping):
                columns |= relevance_tokens(column.get("name"))
        if table and columns:
            answers.append((table, relevance_tokens(table), columns))
    return answers


def _answering_table(
    row: Mapping[str, Any],
    answers: list[tuple[str, set[str], set[str]]],
):
    """The supplied table most plainly about this row, if any is."""
    query: set[str] = set()
    for key in ("process", "risk", "control", "criteria"):
        query |= relevance_tokens(row.get(key))
    for attribute in row.get("control_attributes") or []:
        if isinstance(attribute, Mapping):
            query |= relevance_tokens(attribute.get("key"))
            query |= relevance_tokens(attribute.get("requirement"))
    for table, name_tokens, column_tokens in answers:
        matched = (query & name_tokens) | (query & column_tokens)
        score = TABLE_NAME_WEIGHT * len(query & name_tokens) + len(
            query & column_tokens
        )
        if score >= MIN_TABULAR_RELEVANCE:
            return table, sorted(matched)
    return None


def _untested_population(
    row: Mapping[str, Any],
    answers: list[tuple[str, set[str], set[str]]],
):
    """The table that may answer a row asserting that none can.

    A row with no ``tabular_population`` attribute tells the test worker to
    withhold every table schema, and without schemas ``data`` never enters the
    allowed variants — so the row is not under-tested, it is untestable by
    construction. Absence of a control is precisely when the population matters
    most: it is the only evidence left.

    Reported, never enforced. This began as a rejection and failed three
    consecutive regenerations on rows that were right: competitive bidding,
    vendor due diligence and ERP configuration are documentary because no
    column in the engagement holds a quotation, a due-diligence file or a role
    assignment — yet each names a business noun that some table is named for.
    Measured across 71 attributes of one matrix, column overlap ran 0-4 for
    ``tabular_population`` and 0-5 for ``manual_inspection``: the classes do
    not separate, so no threshold over this signal can carry a veto. The
    classification itself is now the prompt's job, and it does it — that run
    produced 32 population attributes and no inquiry at all.
    """
    attributes = [
        item
        for item in row.get("control_attributes") or []
        if isinstance(item, Mapping)
    ]
    if not attributes:
        return None
    if any(
        item.get("evidence_kind") == "tabular_population"
        or (item.get("evidence_kind") == "transaction_cycle" and item.get("registry"))
        for item in attributes
    ):
        return None
    return _answering_table(row, answers)


def untested_population_rows(
    profiles,
    rows: list[Mapping[str, Any]],
) -> list[str]:
    """Rows an auditor should check are not testable from the populations."""
    answers = tabular_answers(profiles)
    flagged = []
    for row in rows:
        answered = _untested_population(row, answers)
        if answered:
            flagged.append(f"{row.get('risk') or row.get('process')} ({answered[0]})")
    return flagged


def _partition_rcm_rows(
    rows: object,
    request: WorkerRequest,
) -> tuple[list[dict], list[dict]]:
    """Split proposed rows into normalized-valid, failed-with-reasons, and flags.

    Rows are independent artifacts: the executor matches and commits them one at
    a time. Validating them as a single document meant one unsupported operator
    in one comparison of one row discarded twelve correct rows, so the partition
    is what both the repair prompt and the quarantine decision are built on.
    """

    existing_ids = {
        str(row.get("id"))
        for row in _current_rcm_rows(request)
        if isinstance(row, Mapping) and row.get("id")
    }
    answers = _tabular_answers(request)
    sentences = rcm_sentence_index(request)
    supplied_text = _supplied_basis_text(request)
    process_names = _rcm_process_names(request)
    business_cycle = str(request.unit_input.get("business_cycle") or "")
    normalized: list[dict] = []
    failures: list[dict] = []
    flags: list[dict] = []
    for index, row in enumerate(rows or (), start=1):
        # Both callers reach here with different containers: the registered
        # response schema freezes its proposal before the semantic validator
        # runs, so every array in it arrives as a tuple, while the worker's own
        # pre-serialization pass calls this with the plain output of
        # ``json.loads``. Normalizing once, here, is what makes the two agree.
        # They disagreed on a live matrix: nine rows whose ``criteria_refs``
        # was a tuple failed an ``isinstance(..., list)`` the worker's own pass
        # could never see, so the quarantine never engaged and all twenty-seven
        # rows were discarded over citations that were correct.
        row = _plain_json(row)
        try:
            normalized.append(
                _normalized_rcm_row(
                    row,
                    index,
                    existing_ids,
                    answers,
                    sentences,
                    supplied_text,
                    flags,
                    process_names,
                    business_cycle,
                )
            )
        except WorkerResponseValidationError as error:
            errors = list(error.errors)
            failures.append(
                {
                    "index": index,
                    "row": row,
                    "errors": errors,
                    "stage": _failure_stage(index, errors),
                }
            )
    flags.extend(_near_duplicate_flags(rows))
    flags.extend(rcm_content_flags(rows))
    return normalized, failures, flags


#: A row error the attributes call is answerable for. Two shapes, because the
#: row gate reports a wholly absent attribute list as a missing required field
#: and a malformed one through the attribute validator's own paths.
#: Which call owns each error, by the wording the gate reports it in. Read in
#: order, and a row goes back to the *earliest* call any of its errors belongs
#: to: correcting a risk changes the control written against it, so a row that
#: failed on both starts again at the risk.
_STAGE_MARKERS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "risks",
        (
            "is missing process",
            "is missing risk",
            "is missing risk_rating",
            "field process",
            "field risk",
            "field risk_rating",
            "unsupported risk rating",
            "unsupported operation",
            "invalid rcm_id",
            "does not identify an existing RCM row",
            "risk quotes a percentage",
            "risk names the column",
            "is not an object",
        ),
    ),
    (
        "controls",
        (
            "is missing control",
            "field control",
            "unsupported control_type",
            "missing control_type",
            "control_owner",
            "control says what ought to happen",
            "control quotes a percentage",
            "control names the column",
        ),
    ),
    (
        "attributes",
        ("control_attributes",),
    ),
)


def _failure_stage(index: int, errors: list[str]) -> str:
    """Which call is answerable for this row's errors.

    The earliest owner of any of them. A row that failed on its rating *and* on
    its attributes goes back to the risks call, because the control and the
    attributes are written against a risk that is about to change — repairing
    the attributes of a risk that no longer says the same thing corrects
    nothing.

    An error no marker claims routes to ``risks``, which is where the sequence
    starts: an unrecognised failure re-asks everything rather than being
    quietly handed to a call that cannot fix it.
    """

    for stage, markers in _STAGE_MARKERS:
        if any(marker in error for error in errors for marker in markers):
            return stage
    return "risks"


#: The wording rules the template states, as checks rather than as prose. Each
#: was a live defect: a risk quoting "18.64%", a control naming ``GRN_ID_LINK``,
#: a control describing what management ought to do rather than what it does.
_PERCENT = re.compile(r"\d+(\.\d+)?\s*%")
_COLUMN_TOKEN = re.compile(r"\b[A-Z][A-Z0-9]*_[A-Z0-9_]+\b")
#: Recommendations wearing the grammar of a control. Refused on the control
#: field, because a control that does not exist cannot be tested and the design
#: gap is a finding rather than a row.
_ASPIRATIONAL = re.compile(
    r"\b(should|shall|must be (?:established|implemented|introduced|put in place)"
    r"|needs? to be|ought to)\b",
    re.I,
)
#: A system mechanism the basis may not state. Flagged, never refused: the
#: phrasing is sometimes exactly right, and refusing it cost correct rows.
_SYSTEM_ENFORCEMENT = re.compile(
    r"\b(?:system|portal|erp|workflow|application)\b[^.]{0,60}"
    r"\b(?:prevents?|blocks?|enforces?|validates?|restricts?|prohibits?)\b"
    r"|\bonly\b[^.]{0,40}\bselectable\b",
    re.I,
)
_CRITERIA_FLAG_MESSAGES = {
    "criteria_ambiguous": (
        "the quoted criterion appears in more than one supplied document and no "
        "marker distinguished them; the first was cited (\u201c{quote}\u201d)"
    ),
    "criteria_unverified": (
        "the quoted criterion matched no supplied sentence and was cited from "
        "its marker alone (\u201c{quote}\u201d)"
    ),
    "criteria_unresolved": (
        "the quoted criterion matched no supplied sentence, so it carries no "
        "citation (\u201c{quote}\u201d)"
    ),
}
#: Two risks whose normalized words overlap this much are one risk twice. Set
#: high on purpose: near-duplicates are worth merging, and distinct risks in one
#: cycle share a great deal of vocabulary.
_DUPLICATE_OVERLAP = 0.8


def _refuse_forbidden_wording(row: Mapping[str, Any], index: int) -> None:
    """The template's wording rules, checked rather than asked for.

    Prompt-only until now, and recommendation 7 of the quality doc had no
    deterministic check behind it. A percentage in a risk statement
    pre-concludes what fieldwork establishes; a column name ties an
    engagement-independent risk to one corpus's schema.
    """

    problems: list[str] = []
    for field in ("risk", "control"):
        value = str(row.get(field) or "")
        if not value:
            continue
        if _PERCENT.search(value):
            problems.append(
                f"RCM row {index} {field} quotes a percentage; a statistic read "
                "from a profile is not a fact about the population, and a "
                "quantified condition belongs to a test or a finding"
            )
        found = _COLUMN_TOKEN.search(value)
        if found:
            problems.append(
                f"RCM row {index} {field} names the column '{found.group(0)}'; "
                "state it in auditor wording that does not depend on this "
                "corpus's schema"
            )
    control = str(row.get("control") or "")
    if control and _NO_CONTROL not in control.casefold():
        opener = _ASPIRATIONAL.search(control)
        if opener:
            problems.append(
                f"RCM row {index} control says what ought to happen "
                f"('{opener.group(0)}'), not what management asserts is in "
                "place. Describe the control as it operates, or write \"No "
                "control identified\" — a control that does not exist cannot be "
                "tested, and the design gap is a finding rather than a row"
            )
    if problems:
        raise WorkerResponseValidationError(problems)


def _validated_control_owner(
    row: Mapping[str, Any], index: int, supplied_text: str
) -> str:
    """The owner must occur in the basis the turn was shown.

    Exact and cheap, and it is the D4 defect class: a role inferred from the
    nature of the control — an IT owner because the control sounded automated —
    is a false attribution that survives into the working paper. An empty owner
    is a question to put to the client; an invented one is an answer nobody gave.
    """

    stated = str(row.get("control_owner") or "").strip()
    if not stated:
        return ""
    if not supplied_text:
        # Nothing to check against. The response validator runs where no bundle
        # is in hand, and refusing every owner there would reject correct rows.
        return stated
    if " ".join(stated.split()).casefold() not in supplied_text:
        raise WorkerResponseValidationError(
            f"RCM row {index} names control_owner '{stated}', which does not "
            "appear in the planning basis. Leave the field empty rather than "
            "naming a role the basis does not."
        )
    return stated


def _rcm_process_names(request: WorkerRequest) -> list[str]:
    """The step names a row's ``process`` may take, in the cycle's own order."""

    return [
        str(name)
        for name in request.unit_input.get("process_names") or []
        if str(name or "").strip()
    ]


def _process_flags(
    row: Mapping[str, Any],
    index: int,
    process_names: list[str],
) -> list[dict]:
    """A process the cycle does not name. Reported, not refused — yet.

    The shape is what the vocabulary *should* be, and a row outside it is
    either a step the cycle missed or a name the matrix invented. Which of the
    two it is cannot be told from the string, and refusing on the first run of
    this would spend the risks call's one repair re-deriving a whole matrix
    over a disagreement an auditor settles by reading two lists. It becomes a
    row error once a treasuryfull and a procurement regeneration have been read
    (step 5d of docs/rcm-generation-redesign.md).
    """

    if not process_names:
        return []
    process = str(row.get("process") or "").strip()
    if any(process.casefold() == name.casefold() for name in process_names):
        return []
    return [{
        "row_index": index,
        "kind": "process_outside_cycle",
        "message": (
            f"names process \u201c{process}\u201d, which the cycle does not have; "
            f"its steps are: {', '.join(process_names)}"
        ),
    }]


def _control_flags(row: Mapping[str, Any], index: int) -> list[dict]:
    """Reported to the auditor, never refused.

    System-enforcement phrasing is right about as often as it is wrong — the
    basis sometimes does say the portal blocks it — and enforcing the rule
    rejected correct rows. The auditor is told and decides.
    """

    control = str(row.get("control") or "")
    match = _SYSTEM_ENFORCEMENT.search(control)
    if not match:
        return []
    return [{
        "row_index": index,
        "kind": "asserted_system_enforcement",
        "message": (
            f"states that a system enforces something (\u201c{match.group(0)}\u201d); "
            "confirm the planning basis says so, rather than that a field exists"
        ),
    }]


def _near_duplicate_flags(rows: object) -> list[dict]:
    """Two rows stating one risk. Reported with both indices so either can go."""

    tokens: list[tuple[int, set[str]]] = []
    for index, row in enumerate(rows or (), start=1):
        if not isinstance(row, Mapping):
            continue
        words = set(_normalized_quote(row.get("risk")).split())
        if words:
            tokens.append((index, words))
    flags: list[dict] = []
    for position, (left_index, left) in enumerate(tokens):
        for right_index, right in tokens[position + 1:]:
            overlap = len(left & right) / max(1, len(left | right))
            if overlap >= _DUPLICATE_OVERLAP:
                flags.append({
                    "row_index": left_index,
                    "kind": "near_duplicate_risk",
                    "message": (
                        f"states nearly the same risk as row {right_index} "
                        f"({overlap:.0%} of the same words); two rows describing "
                        "one underlying failure are one row"
                    ),
                })
    return flags


def _supplied_basis_text(request: WorkerRequest) -> str:
    """Everything the turn was shown, normalized once for substring checks."""

    parts: list[str] = []
    for item in request.context.items:
        content = item.content
        if isinstance(content, str):
            parts.append(content)
    return " ".join(" ".join(" ".join(parts).split()).casefold().split())


def _validated_control_type(row: Mapping[str, Any], index: int) -> str:
    """What the asserted control does about the error, or nothing where none is.

    Free text until a procurement regeneration wrote the literal "None" on the
    seven rows that had identified no control. It passed — the only check was
    that the field was not empty — and reached the matrix as a control type
    nothing can read. The earlier behaviour was no better: those rows were
    classified ``preventive`` or ``detective``, which states the mechanics of a
    control the row says does not exist.
    """

    stated = str(row.get("control_type") or "").strip()
    asserts_control = _NO_CONTROL not in str(row.get("control") or "").casefold()
    if not asserts_control:
        # A placeholder for the absence is the absence. "None", "N/A" and an
        # empty field are the same answer, and the field is cleared rather than
        # the row refused: the model got the substance right.
        return "" if stated.casefold() in {"", "none", "n/a", "not applicable"} else (
            _control_type_or_refuse(stated, index)
        )
    if not stated:
        raise WorkerResponseValidationError(
            f"RCM row {index} is missing control_type; a row asserting a control "
            f"states whether it is {' or '.join(sorted(_RCM_CONTROL_TYPES))}"
        )
    return _control_type_or_refuse(stated, index)


def _control_type_or_refuse(stated: str, index: int) -> str:
    value = stated.casefold()
    if value not in _RCM_CONTROL_TYPES:
        raise WorkerResponseValidationError(
            f"RCM row {index} has an unsupported control_type '{stated}'; it must "
            f"be exactly one of {', '.join(sorted(_RCM_CONTROL_TYPES))}. Where the "
            "row identifies no control, leave it empty rather than naming a kind "
            "of control that does not exist."
        )
    return value


def _normalized_rcm_row(
    row: object,
    index: int,
    existing_ids: set[str],
    tabular_answers: list[tuple[str, set[str]]] | None = None,
    sentences: list[dict[str, Any]] | None = None,
    supplied_text: str = "",
    flags: list[dict] | None = None,
    process_names: list[str] | None = None,
    business_cycle: str = "",
) -> dict:
    """Validate and normalize exactly one proposed RCM row."""

    if not isinstance(row, Mapping):
        raise WorkerResponseValidationError(f"RCM row {index} is not an object")
    _refuse_forbidden_wording(row, index)
    missing = [key for key in _RCM_REQUIRED_FIELDS if not row.get(key)]
    if missing:
        raise WorkerResponseValidationError(
            f"RCM row {index} is missing {missing[0]}"
        )
    non_string = [
        key for key in _RCM_REQUIRED_FIELDS
        if key != "control_attributes" and not isinstance(row.get(key), str)
    ]
    if non_string:
        raise WorkerResponseValidationError(
            f"RCM row {index} field {non_string[0]} must be a string"
        )
    if str(row.get("risk_rating")).casefold() not in _RCM_RISK_RATINGS:
        raise WorkerResponseValidationError(
            f"RCM row {index} has an unsupported risk rating; it must be exactly "
            f"one of {', '.join(sorted(_RCM_RISK_RATINGS))}"
        )
    control_type = _validated_control_type(row, index)
    control_owner = _validated_control_owner(row, index, supplied_text)
    if flags is not None:
        flags.extend(_control_flags(row, index))
        flags.extend(_process_flags(row, index, list(process_names or [])))
    criteria_refs, criteria_flag = resolve_criteria(
        row.get("criteria"), row.get("criteria_hint"), list(sentences or [])
    )
    if criteria_flag and flags is not None:
        flags.append({
            "row_index": index,
            "kind": criteria_flag,
            "message": _CRITERIA_FLAG_MESSAGES[criteria_flag].format(
                quote=str(row.get("criteria") or "")[:120]
            ),
        })
    try:
        attributes = cycle_vouching.validate_control_attributes(
            _plain_json(row.get("control_attributes"))
        )
    except cycle_vouching.CycleSchemaError as error:
        # Every independent attribute and comparison violation, each carrying its
        # own path, rather than the first one found.
        raise WorkerResponseValidationError(
            [f"RCM row {index}: {message}" for message in error.errors]
        ) from error
    # The cycle names itself, and every row of the matrix belongs to it. The
    # row's own answer is kept only where no cycle has been designed, which is
    # the state an engagement is in before the shape exists.
    expected_cycle = (
        str(business_cycle).strip() or str(row.get("business_cycle") or "").strip()
    )
    operation = str(row.get("operation") or "").strip().lower()
    if operation not in {"update", "create"}:
        raise WorkerResponseValidationError(
            f"RCM row {index} has an unsupported operation; it must be exactly "
            "'update' or 'create'"
        )
    if operation == "update":
        try:
            row_id = _canonical_rcm_id(row.get("rcm_id"))
        except ValueError:
            raise WorkerResponseValidationError(
                f"RCM row {index} has an invalid rcm_id"
            )
        if not row_id or row_id not in existing_ids:
            raise WorkerResponseValidationError(
                f"RCM row {index} does not identify an existing RCM row"
            )
    return {
        **{
            key: value
            for key, value in _plain_json(row).items()
            if key in _RCM_ROW_KEYS
        },
        "operation": operation,
        "business_cycle": expected_cycle,
        "control_type": control_type,
        "control_owner": control_owner,
        "control_attributes": attributes,
        # Resolved locally from the quote, so the criterion carries a pointer to
        # the sentence it rests on and the model never writes an identifier.
        "criteria_refs": criteria_refs,
    }


# A memo names a risk theme in one of three shapes: a sub-heading, a list item
# that leads with the theme in bold, or a paragraph that leads with it in bold.
# All three are enumerations; which one a given memo uses is a formatting choice
# the reconciliation must not depend on. It has depended on it twice — a
# regenerated APM moved its fraud risks from sub-headings to bold bullets, and
# the coverage check went from enforcing six themes to enforcing none without
# saying so; then an expenses APM wrote its seven key risks as bold-led
# paragraphs and the cycle was designed against the three fraud themes alone.
_BOLD_LED_ITEM = re.compile(r"^\s*[-*]\s+\*\*\s*(.+?)\s*:?\s*\*\*", re.MULTILINE)
# The paragraph shape numbers its themes where the bullet shape lets the marker
# do it, so the enumerator is part of the formatting and not of the theme:
# "**1. Authorisation...**" is the same theme as "- **Authorisation...**", and a
# theme carrying a "1. " no matrix row will ever write is owned by nothing.
_BOLD_LED_PARAGRAPH = re.compile(
    r"^\*\*\s*(?:\d+[.)]\s*)?(.+?)\s*:?\s*\*\*", re.MULTILINE
)


def _section_themes(body: str) -> list[str]:
    """The themes one risk section enumerates, by the first shape it uses.

    A section enumerates at one level. Where it has sub-headings those are its
    themes, and the bullets beneath them are detail within a theme — reading
    both turns a per-theme checklist into nine more themes, each demanding its
    own row. So the shapes are a ladder and not a union: each rung is consulted
    only where every rung above it found nothing.

    The ordering is what keeps the widest rung safe. Bold-led paragraphs are
    also how a memo writes a labelled aside — "**Planned response.** ..." — and
    reading those as themes puts a theme nobody will ever own into the cycle's
    partition. Every memo observed that carries such an aside enumerates its
    actual themes as headings or bullets, so the ladder settles above the
    paragraph rung and never sees it.
    """
    headed = [
        match.group(2).strip()
        for match in _HEADING.finditer(body)
        if len(match.group(1)) == 3
    ]
    bulleted = [match.group(1).strip() for match in _BOLD_LED_ITEM.finditer(body)]
    lead = [match.group(1).strip() for match in _BOLD_LED_PARAGRAPH.finditer(body)]
    return headed or bulleted or lead


def planned_risk_themes(apm_markdown: str) -> list[str]:
    """The themes the APM organises its risk assessment under.

    Scoped by the word "risk" in the parent heading rather than by the shipped
    template's exact wording, so a firm that renames the section keeps the
    check. A section that enumerates nothing contributes nothing — but see
    :func:`unstructured_risk_sections`, because that is worth saying out loud
    rather than passing as coverage.
    """
    themes: list[str] = []
    for heading, body in _section_bodies(apm_markdown).items():
        if "risk" not in heading:
            continue
        themes.extend(_section_themes(body))
    return _distinct_themes(dict.fromkeys(theme for theme in themes if theme))


def _distinct_themes(themes) -> list[str]:
    """Drop a theme that only restates a fuller one in the same memorandum.

    A memo names its lens in full under the first process it applies to and
    abbreviates it under the rest — "Segregation of incompatible duties." then
    "Segregation." three times. Exact-string dedup keeps both, and the pair does
    not behave alike: the fuller one is owned by the row that answers it while
    the bare one, carrying a single abstract noun no row writes, is owned by
    nothing. That failed matrices for their vocabulary rather than their
    coverage. The fuller wording is kept because it is the memo's own statement
    of the theme; the abbreviation is shorthand for it.
    """
    tokens = {theme: _comparable(theme) for theme in themes}
    return [
        theme
        for theme in themes
        if tokens[theme]
        and not any(
            other != theme and tokens[theme] < tokens[other] for other in themes
        )
    ]


# What the memorandum could not settle lives under a section of its own. Which
# words head it is a template choice — a firm may call it assumptions,
# limitations, or matters for the auditee — so this is scoped by what the
# heading means rather than by the shipped template's exact wording.
_MATTERS_HEADING = re.compile(r"assumption|matters|limitation|outstanding", re.I)
_LIST_MARKER = re.compile(r"^[-*]\s+(.*)$")


def _list_items(body: str) -> list[str]:
    """Top-level list items of a Markdown block, each carried whole.

    Walked line by line rather than matched by one regex, because a matter is a
    sentence and a sentence wraps: a bullet's continuation lines belong to it,
    and a bullet indented under it qualifies it rather than adding one. A
    per-line regex truncated both — the first at its line break, the second into
    a matter of its own.
    """
    items: list[list[str]] = []
    base: int | None = None
    for raw in body.splitlines():
        line = raw.rstrip()
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip())
        marker = _LIST_MARKER.match(stripped)
        if marker and (base is None or indent <= base):
            base = indent if base is None else min(base, indent)
            items.append([marker.group(1).strip()])
        elif items:
            # A continuation, whether it wraps the sentence or nests under it.
            items[-1].append(marker.group(1).strip() if marker else stripped)
    return [" ".join(part for part in item if part).strip() for item in items]


def planning_matters(apm_markdown: str) -> list[str] | None:
    """The matters the memorandum recorded as unresolved, or None if it has no
    section for them.

    The distinction is the point. ``[]`` is the memorandum answering that
    nothing is outstanding — the template asks for a sentence and no bullets in
    that case — while ``None`` is a memorandum that was never asked, which is
    every APM drafted before the section existed. Reporting both as "no matters"
    would state a clean plan on a memorandum that simply has nothing to say.
    """
    found: list[str] = []
    seen = False
    for heading, body in _section_bodies(apm_markdown).items():
        if not _MATTERS_HEADING.search(heading):
            continue
        seen = True
        headed = [
            match.group(2).strip()
            for match in _HEADING.finditer(body)
            if len(match.group(1)) == 3
        ]
        # Unlike a risk section — where bullets are detail beneath an
        # enumerated theme and only the theme's name is wanted — here the
        # bullets *are* the enumeration, and the sentence after the lead is the
        # reason the matter has to be resolved.
        found.extend(headed or _list_items(body))
    if not seen:
        return None
    return list(dict.fromkeys(item for item in found if item))


# A bullet's bold lead names the theme; the sentence after it is what the memo
# actually committed to. ``_BOLD_LED_ITEM`` captures only the name, which is
# what the enumeration should report — but scoring coverage against a name
# alone asks a matrix to repeat a label rather than answer a commitment, and
# fraud-frame labels ("Opportunity.") are words no control matrix will ever
# write. Both are captured here so ownership can read the commitment.
#
# The name is held to one line, exactly as ``_BOLD_LED_ITEM`` holds it, because
# the two have to enumerate the same themes. Read under DOTALL it did not: an
# unclosed ``**`` hunted across lines for its partner and took the *next*
# bullet's opening marker instead. A memo wrote "- **Collusion / rate
# manipulation.</b>." and the match ran on to swallow the bullet after it, so
# "Suspension avoidance." kept its place in the enumeration but lost its body
# here. Scored against the bare label it shared no word with the row that
# answered it in full, and a 26-row matrix was rejected twice for a coverage
# gap that did not exist. A malformed bullet may cost its own body; it may not
# cost its neighbour's.
_BOLD_LED_BODY = re.compile(
    r"^[^\S\n]*[-*][^\S\n]+\*\*[^\S\n]*([^\n]+?)[^\S\n]*:?[^\S\n]*\*\*"
    r"(.*?)(?=^[^\S\n]*[-*][^\S\n]+\*\*|\Z)",
    re.MULTILINE | re.DOTALL,
)


def risk_theme_texts(apm_markdown: str) -> dict[str, str]:
    """Each theme with the prose stating what the memo planned for it.

    Keyed by the same name :func:`planned_risk_themes` reports, so a caller can
    score against the commitment and still name the theme the way the memo did.
    A theme carrying no body — a sub-heading, or a bullet that is only a label —
    maps to itself, which is the most that can be read of it.
    """
    texts: dict[str, str] = {}
    for heading, body in _section_bodies(apm_markdown).items():
        if "risk" not in heading:
            continue
        if [match for match in _HEADING.finditer(body) if len(match.group(1)) == 3]:
            continue
        for match in _BOLD_LED_BODY.finditer(body):
            name = match.group(1).strip()
            if name:
                texts.setdefault(name, f"{name} {match.group(2).strip()}".strip())
    return texts


def unstructured_risk_sections(apm_markdown: str) -> list[str]:
    """Risk sections carrying substantive prose that enumerate no theme.

    Not an error: a memo may argue its risk assessment in continuous prose, and
    a matrix built from that is not thereby incomplete. It is a degradation of
    what the reconciliation can check, and degradation that says nothing is how
    this check silently stopped covering fraud.

    Read through the same ladder as :func:`planned_risk_themes`, so the two can
    never disagree about whether a section enumerated: a section this function
    stays quiet about is one that section contributed themes from, and a shape
    the ladder cannot read is named here rather than passing as coverage.
    """
    quiet = []
    for heading, body in _section_bodies(apm_markdown).items():
        if "risk" not in heading or len(body.split()) < 40:
            continue
        if not _section_themes(body):
            quiet.append(heading)
    return quiet


# Shortest token that may be matched as a prefix of a longer one. Below this,
# prefixes stop being word stems: "pay" would tie "payment" to "payable".
_MIN_STEM = 5


# Words a theme and a row share by writing English, not by covering the same
# risk. Scoring counted them, so a padded theme was owned by any row at all:
# "Compliance with the entity's own stated policy." passed on ``the``, while
# "Compliance." — the same lens, stated bare — failed. A match has to mean a
# shared audit word to mean anything.
_FUNCTION_WORDS = frozenset({
    "also", "all", "and", "any", "are", "been", "being", "but", "can", "could",
    "each", "for", "from", "had", "has", "have", "how", "into", "its", "may",
    "might", "must", "nor", "not", "onto", "own", "shall", "should", "some",
    "such", "than", "that", "the", "their", "them", "then", "there", "these",
    "they", "this", "those", "upon", "was", "were", "what", "when", "where",
    "which", "who", "whom", "whose", "why", "will", "with", "would",
})


def _comparable(value: object) -> set[str]:
    """Tokens normalized enough to survive ordinary variation in wording.

    A memo writes "circumvention" where a matrix row writes "circumvent", and
    "unauthorised" where another writes "unauthorized". Neither difference is a
    coverage gap, and both defeated exact token equality — the first draft of
    this check reported three owned themes as unowned for no better reason.
    """
    return {
        token.replace("isa", "iza").replace("ise", "ize").replace("yse", "yze")
        for token in relevance_tokens(value)
        if token not in _FUNCTION_WORDS
    }


def _shares(left: set[str], right: set[str]) -> int:
    """How many of ``left``'s tokens some token of ``right`` matches."""
    matched = 0
    for token in left:
        if token in right or any(
            (other.startswith(token) and len(token) >= _MIN_STEM)
            or (token.startswith(other) and len(other) >= _MIN_STEM)
            for other in right
        ):
            matched += 1
    return matched


def _theme_ownership(
    themes: list[str],
    rows: list[dict],
    texts: Mapping[str, str] | None = None,
) -> list[tuple[str, int]]:
    """Each theme with the best overlap any one row achieves against it.

    Read across the control as well as the process and risk, because that is
    what the failure this raises tells the model to fix — "add a row whose risk
    *and control* concern each" — and a row that answered the theme in its
    control was being failed for it. ``texts`` supplies what the memo said about
    each theme where the caller has it; a theme falls back to its own name.
    """
    owned = [
        _comparable(row.get("process"))
        | _comparable(row.get("risk"))
        | _comparable(row.get("control"))
        for row in rows
    ]
    scored = []
    for theme in themes:
        tokens = _comparable((texts or {}).get(theme) or theme)
        if not tokens:
            continue
        best = max((_shares(tokens, row_tokens) for row_tokens in owned), default=0)
        scored.append((theme, best))
    return scored


def _unowned_themes(
    themes: list[str], rows: list[dict], texts: Mapping[str, str] | None = None
) -> list[str]:
    """Risk themes the APM plans for that no proposed row so much as mentions.

    The matrix is the APM's risk assessment made testable. A theme the memo
    committed to and the matrix never converts into a control is how a planned
    response becomes no procedure at all — which is what happened to goods
    receipt: raised in planning, never a row, so the invoices with no receipt
    evidence had no control to fail.

    Reserved for a theme with no lexical connection to any row at all. See
    :data:`MIN_THEME_MATCH`: a stricter bar measures phrasing rather than
    coverage, and a matrix may not be judged on phrasing.
    """
    return [
        theme
        for theme, best in _theme_ownership(themes, rows, texts)
        if best < MIN_THEME_MATCH
    ]


def unowned_themes(apm_markdown: str, rows: list[dict]) -> list[str]:
    """Planned risk themes no row in the matrix so much as mentions.

    Reported to the auditor rather than enforced, which is a deliberate trade of
    coverage assurance for generation robustness. As a gate this measured what
    it could parse rather than what the matrix covered, and twice threw away a
    matrix that answered the theme: once on "Suspension avoidance." — a
    malformed bullet elsewhere in the memo cost this theme its body, leaving a
    two-word label to match against — and once on "Fraud risks considered.",
    a sub-heading that never had a body to lose because sections written as
    sub-headings are not read here at all. Each rejection cost the run two
    model calls and every row it had drafted, and neither named a real gap.

    A label the matrix does not repeat is not evidence the matrix skipped the
    theme, so it cannot decide whether a matrix is acceptable. It is still the
    sharpest coverage signal available — a theme nothing discusses is exactly
    how a planned response becomes no procedure, which is what happened to goods
    receipt: raised in planning, never a row, so the invoices with no receipt
    evidence had no control to fail. The auditor decides, on a matrix that
    exists rather than on one that was discarded.
    """
    return _unowned_themes(
        planned_risk_themes(apm_markdown), rows, risk_theme_texts(apm_markdown)
    )


def weakly_owned_themes(apm_markdown: str, rows: list[dict]) -> list[str]:
    """Themes whose ownership rests on a single shared word.

    Reported to the auditor rather than enforced. On a matrix that genuinely
    covered every theme, three of ten sat here — so this cannot decide whether
    a matrix is acceptable, and saying so is the whole of its usefulness.

    Scored against the theme's name alone, unlike the gate in
    :func:`_unowned_themes`. The gate asks whether the matrix converted the
    memo's commitment at all, which is a question about the commitment; this
    asks whether the connection is thin, and against a whole paragraph of body
    prose two shared words are free, which would retire the report without
    anything saying so. Naming the lens is the thin-coverage signal worth
    keeping: a matrix that answers "Segregation of incompatible duties." while
    never writing the word is exactly what an auditor should be told.
    """
    return [
        theme
        for theme, best in _theme_ownership(planned_risk_themes(apm_markdown), rows)
        if best == MIN_THEME_MATCH
    ]


# The language in which one record is asserted to agree with another. Ordinary
# audit vocabulary, not a domain's: the same words state that a payroll payment
# agrees to an approved rate and that an invoice agrees to its purchase order.
_AGREEMENT = re.compile(
    r"\b(agree\w*|match\w*|reconcil\w*|equal\w*|exceed\w*|consistent|"
    r"tally|tallies|corroborat\w*|within)\b",
    re.IGNORECASE,
)
_VALUED = re.compile(
    r"\b(amount\w*|total\w*|value\w*|price\w*|quantit\w*|cost\w*|sum|rate\w*)\b",
    re.IGNORECASE,
)
# Populations carrying a summable column. Two or more of them means the
# engagement records what a transaction is worth in more than one place, and
# whether those places agree is an assertion the matrix has to carry.
MIN_VALUED_POPULATIONS = 2


def _valued_populations(request: WorkerRequest) -> list[str]:
    """Imported tables carrying at least one column whose total means something."""
    tables = []
    for profile in _supplied_items(request, "table_profiles"):
        if not isinstance(profile, Mapping):
            continue
        if any(
            isinstance(column, Mapping) and column.get("sum") is not None
            for column in profile.get("columns") or []
        ):
            tables.append(str(profile.get("table") or ""))
    return [table for table in tables if table]


def _asserts_agreement(rows: list[Mapping[str, Any]]) -> bool:
    """Whether any requirement states that recorded values agree with each other."""
    for row in rows:
        for attribute in row.get("control_attributes") or []:
            if not isinstance(attribute, Mapping):
                continue
            requirement = str(attribute.get("requirement") or "")
            if _AGREEMENT.search(requirement) and _VALUED.search(requirement):
                return True
    return False


def document_level_errors(
    request: WorkerRequest,
    rows: list[Mapping[str, Any]],
) -> list[str]:
    """Quality failures of the matrix as a whole rather than of any one row.

    Judged against every row the model wrote, including rows that failed their
    own validation: a row needing a small correction still states its risk, and
    holding its subject against it would report coverage gaps that vanish the
    moment the row is repaired.

    Collected rather than raised one at a time. Each gate that fires in its own
    turn costs a repair attempt, and with one attempt available a matrix that
    tripped a row rule first could never reach these at all — which is exactly
    how a regeneration failed with the row errors fixed and this unreported.
    """
    errors: list[str] = []
    existing = [
        row for row in _current_rcm_rows(request) if isinstance(row, Mapping)
    ]
    everything = [*existing, *rows]
    # Theme coverage was judged here once. It is reported to the auditor now
    # instead — see :func:`unowned_themes` for what it cost as a gate.
    #
    # The three-way match's third leg. Sequence and authorization are what a
    # matrix reaches for unprompted; agreement of the amounts is what it omits,
    # and it is where the largest single exception in this engagement lived —
    # an invoice of 80,000,000 billed against a purchase order of 8,000,000,
    # with no requirement anywhere it could fail.
    valued = _valued_populations(request)
    if len(valued) >= MIN_VALUED_POPULATIONS and not _asserts_agreement(everything):
        errors.append(
            f"{counted(len(valued), 'imported population')} record what a "
            f"transaction is worth ({', '.join(sorted(valued))}), and no control "
            "requirement asserts that those recorded values agree with each "
            "other. Add the requirement to the row that owns the matching or "
            "approval control."
        )
    return errors


def validate_rcm_proposal(
    proposal: Mapping[str, Any],
    request: WorkerRequest,
) -> Mapping[str, Any]:
    """Apply the RCM engagement quality gate against current durable row ids."""
    rows = proposal.get("rows")
    if not isinstance(rows, (list, tuple)) or not rows:
        raise WorkerResponseValidationError("no RCM rows were proposed")
    normalized, failures, flags = _partition_rcm_rows(rows, request)
    proposed = [row for row in rows if isinstance(row, Mapping)]
    problems = [
        message for failure in failures for message in failure["errors"]
    ] + document_level_errors(request, proposed)
    if problems:
        raise WorkerResponseValidationError(problems)
    accepted: dict[str, Any] = {"rows": normalized}
    quarantined = proposal.get("quarantined")
    if isinstance(quarantined, (list, tuple)) and quarantined:
        accepted["quarantined"] = [_plain_json(item) for item in quarantined]
    considered = normalized_considered(proposal.get("considered"))
    if considered:
        accepted["considered"] = considered
    if flags:
        # Reported, never enforced. Each is a judgement an auditor makes better
        # than a regex: whether the basis really does say the portal blocks it,
        # whether two similar risks are one. ``_validated_rcm`` in the executor
        # reads ``rows`` alone, so nothing downstream changes shape.
        accepted["flags"] = flags
    return accepted


def _rcm_activity(request: WorkerRequest, worker_kind: str) -> dict:
    activity = dict(request.activity)
    activity.setdefault(
        "context_metrics",
        {
            "worker_kind": worker_kind,
            "total_characters": request.context.supplied_size.characters,
            "estimated_tokens": request.context.supplied_size.estimated_tokens,
            "selected_items": request.context.supplied_size.items,
        },
    )
    return activity


def _rcm_risks_user(request: WorkerRequest) -> str:
    """The risks call's message: the memorandum, the methodology, and no more.

    Documents, table profiles, small-table rows and table metadata are in the
    bundle and are withheld from here. A risk is what could go wrong in this
    cycle whether or not this engagement's data happens to show it, and a turn
    shown the evidence writes the evidence back as risks.

    ``EXISTING RISKS`` is the risk half of the current rows and nothing else:
    the call revises risks, so the controls and attributes already on those rows
    would only invite it to restate them.
    """

    template = str(_resolved_item(request, "rcm_template") or "")
    current_apm = str(_resolved_item(request, "current_apm") or "")
    instruction = auditor_instruction(request)
    return json.dumps(
        {
            "ACTIVE RISK TEMPLATE (verbatim)": template,
            **_matrix_focus(request),
            "REVISED APM": current_apm,
            **({"auditor_instruction": instruction} if instruction else {}),
            # The closed vocabulary. Supplied even when empty, so the rule in
            # the system prompt is never left pointing at a key that is not
            # there — an engagement with no cycle designed gets an empty list
            # and the flag below rather than silence.
            "PROCESS NAMES": _rcm_process_names(request),
            # The themes the memorandum plans a response for, as headings, so
            # `considered` can name each exactly. Paraphrased ("Rates and
            # valuation" for "Rates and notionals not economic"), they never
            # matched the theme check and every answered theme still warned.
            "MEMORANDUM THEMES": planned_risk_themes(current_apm),
            "BUSINESS CYCLE": str(request.unit_input.get("business_cycle") or ""),
            "EXISTING RISKS": [
                {
                    "rcm_id": str(row.get("id") or ""),
                    "process": str(row.get("process") or ""),
                    "risk": str(row.get("risk") or ""),
                    "risk_rating": str(row.get("risk_rating") or ""),
                }
                for row in _current_rcm_rows(request)
                if isinstance(row, Mapping)
            ],
            # Risks taken out of the matrix on purpose. The commit will not add
            # one back, so a row spent on it is a row lost.
            "RETIRED RISKS": [
                {
                    "process": str(row.get("process") or ""),
                    "risk": str(row.get("risk") or ""),
                    "reason": str(row.get("reason") or ""),
                }
                for row in _supplied_items(request, "retired_rcm")
                if isinstance(row, Mapping)
            ],
            "RESOLVED CONTEXT": _context_from_sources(
                request, "planning_context", "methodology"
            ),
            "INSTRUCTIONS": (
                "Return the full set of proposed risks and what you considered. "
                "First write one row per distinct duty the memorandum describes "
                "for each in-scope step. Then add gap rows only for concrete, "
                "in-scope failures no duty covers. Record every other risk you "
                "weighed, and every memorandum theme no row answers, in "
                "`considered` with its disposition and reason, and account for "
                "every MEMORANDUM THEME there by its exact heading. For an existing "
                "risk, include operation='update' and its exact rcm_id. Use "
                "operation='create' only for a genuinely uncovered risk. "
                "Omission never deletes an existing row."
            ),
        },
        separators=(",", ":"),
        ensure_ascii=False,
    )


def _controls_user(request: WorkerRequest, rows: list[dict]) -> str:
    """The controls call's message: the settled risks, and the basis to read.

    The one call given the engagement's own material, because describing what
    management asserts is grounded reading. No citation register: a criterion
    is quoted and matched back to its sentence locally, so nothing here is an
    identifier the model has to copy.

    The memorandum is deliberately not here, and it was tried. Adding it moved
    every criterion onto it: nine of nine on one treasury regeneration were
    quoted verbatim from the memo, and the memo is generated planning prose
    carrying no ``[C...]`` anchors, so that engagement went from ten of ten
    criteria carrying a citation to none. A criterion should rest on the policy
    the entity issued, not on this memorandum's paraphrase of it.

    Nothing else about that change survived inspection. It appeared to improve
    control identification and attribute enumeration, but ``risk_rating`` — a
    field this call does not write, produced by a turn identical across both
    variants — moved by up to 34 points between the same two runs. One run per
    variant cannot separate an effect that size from the noise, and only the
    citation displacement was verified directly, by reading where the quotes
    came from.
    """

    instruction = auditor_instruction(request)
    return json.dumps(
        {
            "ACTIVE CONTROL TEMPLATE (verbatim)": str(
                _resolved_item(request, "rcm_controls_template") or ""
            ),
            **({"auditor_instruction": instruction} if instruction else {}),
            "RISKS": [
                {
                    "row_index": index,
                    "process": str(row.get("process") or ""),
                    "risk": str(row.get("risk") or ""),
                    "risk_rating": str(row.get("risk_rating") or ""),
                }
                for index, row in enumerate(rows, start=1)
            ],
            "RESOLVED CONTEXT": _context_from_sources(
                request,
                RCM_DOCUMENT_SOURCE_ID,
                "requirement_mappings",
                "small_table_rows",
                "table_profiles",
                "table_metadata",
            ),
            "INSTRUCTIONS": (
                "Return one controls entry per supplied row, each carrying its "
                "exact row_index. Describe the control management asserts is in "
                "place against that row's risk, or write \"No control "
                "identified\". Every row gets an entry: a row you omit reaches "
                "the gate with no control and fails there."
            ),
        },
        separators=(",", ":"),
        ensure_ascii=False,
    )


def _with_controls(
    request: WorkerRequest,
    gateway: ModelGateway,
    attempt: WorkerAttempt,
    rows: list[dict],
) -> list[dict]:
    """Ask for the controls of these risks and splice them on."""

    if not rows:
        return rows
    response = gateway.complete(
        RCM_CONTROLS_SYSTEM,
        _controls_user(request, rows),
        _rcm_activity(request, "rcm_controls"),
        attempt=attempt.number,
    )
    try:
        return _merged_controls(rows, response)
    except WorkerResponseValidationError:
        # Nothing to splice. The rows reach the gate without a control and fail
        # there as such, which is bounded and repairable.
        return rows


#: What the controls call owns. A field outside this set arriving in its
#: response is discarded rather than spliced: the risks are settled, and a
#: control turn quietly re-rating one is the failure this split exists to stop.
_RCM_CONTROL_FIELDS = frozenset(
    {"control", "control_type", "control_owner", "criteria", "criteria_hint"}
)


def _merged_controls(rows: list[dict], response: str) -> list[dict]:
    """Write returned controls onto the risks that asked for them, by index."""

    entries = _first_json_object(response).get("controls")
    if not isinstance(entries, list):
        raise WorkerResponseValidationError(
            "the controls response must be a JSON object with a `controls` array"
        )
    by_index: dict[int, dict] = {}
    for entry in entries:
        if not isinstance(entry, Mapping):
            continue
        try:
            index = int(entry.get("row_index"))
        except (TypeError, ValueError):
            continue
        by_index[index] = {
            key: _plain_json(value)
            for key, value in entry.items()
            if key in _RCM_CONTROL_FIELDS
        }
    return [
        {**row, **by_index[index]} if index in by_index else row
        for index, row in enumerate(rows, start=1)
    ]


def _parsed_rows(response: str) -> list[dict]:
    """Parse a `rows` document, raising the schema error the registry expects."""

    parsed = _rcm_response_schema(response)
    return [_plain_json(row) for row in parsed["rows"]]


def _stripped_fence(response: str) -> str:
    value = str(response or "").strip()
    fenced = re.fullmatch(
        r"```(?:json)?\s*\n?(.*?)\n?```",
        value,
        re.DOTALL | re.IGNORECASE,
    )
    return fenced.group(1).strip() if fenced else value


def _first_json_object(response: str) -> dict:
    """Return the first complete JSON object in the response.

    ``json.loads`` requires the *entire* string to be one value, so a complete
    object followed by a couple of stray closing brackets is discarded whole. A
    live 24-row draft was lost exactly that way: valid JSON, then a trailing
    ``]}`` from the model closing brackets it had already closed.

    Only *surplus* is tolerated, never shortfall. A truncated object still fails
    to decode and is still rejected, so this cannot turn a partial draft into a
    document that looks complete.
    """

    value = _stripped_fence(response)
    start = value.find("{")
    if start < 0:
        raise WorkerResponseValidationError(
            "the response is not a valid JSON object"
        )
    try:
        payload, _ = json.JSONDecoder().raw_decode(value[start:])
    except json.JSONDecodeError:
        raise WorkerResponseValidationError(
            "the response is not a valid JSON object"
        )
    if not isinstance(payload, dict):
        raise WorkerResponseValidationError("the response must be a JSON object")
    return payload


def _repair_scoped_rows(
    rows: list[dict],
    failures: list[dict],
    response: str,
) -> list[dict]:
    """Splice corrected rows back over exactly the rows that failed.

    Rows that validated are carried through as the identical objects that were
    parsed, never re-serialized from a second model turn, so a repair cannot
    quietly reword a row it was not asked about.

    A corrected row may arrive flat, carrying ``row_index`` beside its own
    fields, or nested under ``row`` the way the request presented it. Both are
    accepted: the model echoed the request envelope on a real engagement, every
    corrected row spliced in as ``{"row": {…}}`` with no process and no risk of
    its own, and nineteen good rows were replaced by empty ones without a word.
    """

    corrected = _first_json_object(response)
    if not isinstance(corrected.get("rows"), list):
        raise WorkerResponseValidationError(
            "the repair response must be a JSON object with a `rows` array"
        )
    by_index: dict[int, dict] = {}
    scoped = {failure["index"] for failure in failures}
    for entry in corrected["rows"]:
        if not isinstance(entry, Mapping):
            continue
        try:
            index = int(entry.get("row_index"))
        except (TypeError, ValueError):
            continue
        if isinstance(entry.get("row"), Mapping):
            entry = {"row_index": index, **entry["row"]}
        if index in scoped:
            by_index[index] = {
                key: _plain_json(value)
                for key, value in entry.items()
                if key != "row_index"
            }
    return [by_index.get(index, row) for index, row in enumerate(rows, start=1)]


def _quarantined(failures: list[dict]) -> list[dict]:
    """Project unrepairable rows into the durable record of what was dropped."""

    quarantined: list[dict] = []
    for failure in failures:
        row = failure["row"] if isinstance(failure["row"], Mapping) else {}
        quarantined.append(
            {
                "process": str(row.get("process") or ""),
                "risk": str(row.get("risk") or ""),
                "errors": list(failure["errors"]),
            }
        )
    return quarantined


def run_rcm_worker(
    request: WorkerRequest,
    gateway: ModelGateway,
    attempt: WorkerAttempt,
) -> str:
    """Author one RCM revision from the supplied bundle.

    Three calls at three altitudes, because they are three different jobs.

    Risks is domain recall: what could go wrong in this cycle, from knowledge of
    the cycle, and it is shown the memorandum and no engagement material at all
    — a risk set assembled from the supplied evidence is a description of the
    evidence. Controls is grounded reading: what management asserts it does,
    which needs the documents and the profiles and is the only call given them.
    Attributes is classification from supplied lists.

    Fused, a defect in any one cost the whole output, and the whole output was
    the largest completion in the system. Split, a repair is scoped to the rows
    that failed and routed to the call whose job it was.

    What a transaction-cycle attribute must *show* is settled further
    downstream still, when its test is written against the cycle's approved
    rules.
    """

    if attempt.is_repair:
        if attempt.previous_response is None:
            raise WorkerContractError("An RCM repair requires the previous response.")
        return _repaired_rcm(request, gateway, attempt, _rcm_risks_user(request))
    response = gateway.complete(
        RCM_RISKS_SYSTEM,
        _rcm_risks_user(request),
        _rcm_activity(request, "rcm_risks"),
        attempt=attempt.number,
    )
    try:
        rows = _parsed_rows(response)
    except WorkerResponseValidationError:
        # A worker returns response text; the registry owns rejection and the
        # bounded repair that follows it. Raising from here would escape that
        # loop entirely, so an unusable draft is handed back verbatim to be
        # rejected — and repaired — through the normal path. Nothing is spent on
        # the later calls over rows that do not parse.
        return response
    considered = _parsed_considered(response)
    rows = _with_controls(request, gateway, attempt, rows)
    return _rcm_document(
        request,
        attempt,
        _with_attributes(request, gateway, attempt, rows),
        considered,
    )


def _attributes_user(request: WorkerRequest, rows: list[dict]) -> str:
    """The attributes call's message: the rows, and where an answer could live.

    No engagement prose. This call classifies, and the documents and profiles
    that would let it second-guess a risk are exactly what it must not do.
    Tables by name and column name, record kinds by name and count: enough to
    answer "can the population answer this, or does it need the documents",
    which is the whole of what ``evidence_kind`` asks.
    """

    instruction = auditor_instruction(request)
    return json.dumps(
        {
            **({"auditor_instruction": instruction} if instruction else {}),
            "ROWS": [
                {
                    "row_index": index,
                    "process": str(row.get("process") or ""),
                    "risk": str(row.get("risk") or ""),
                    "control": str(row.get("control") or ""),
                    "control_type": str(row.get("control_type") or ""),
                }
                for index, row in enumerate(rows, start=1)
            ],
            "TABLES": _table_column_names(request),
            "DOCUMENT TYPES HELD": _plain_json(
                request.unit_input.get("document_types") or []
            ),
            "ACTIVE ATTRIBUTE TEMPLATE (verbatim)": str(
                _resolved_item(request, "rcm_attributes_template") or ""
            ),
            "INSTRUCTIONS": (
                "Return one attributes entry per supplied row, each carrying "
                "its exact row_index and its control_attributes. Every row "
                "gets an entry: a row you omit reaches the gate with no "
                "attributes and fails there."
            ),
        },
        separators=(",", ":"),
        ensure_ascii=False,
    )


def _table_column_names(request: WorkerRequest) -> list[dict]:
    """Each supplied population as its name and its column names.

    Not the profile. A null percentage or a maximum says nothing about where an
    answer lives, and reading one as an exception rate is the mistake the
    template spends a section warning against — so this call is never shown a
    statistic it could misread.
    """

    tables: list[dict] = []
    for item in _supplied_items(request, "table_metadata"):
        if not isinstance(item, Mapping):
            continue
        name = str(item.get("table") or item.get("name") or "")
        columns = [
            str(column.get("name") or "")
            for column in item.get("columns") or []
            if isinstance(column, Mapping) and column.get("name")
        ]
        if name:
            tables.append({"table": name, "columns": columns})
    return tables


def _with_attributes(
    request: WorkerRequest,
    gateway: ModelGateway,
    attempt: WorkerAttempt,
    rows: list[dict],
) -> list[dict]:
    """Ask for the attributes of these rows and splice them on."""

    if not rows:
        return rows
    response = gateway.complete(
        RCM_ATTRIBUTES_SYSTEM,
        _attributes_user(request, rows),
        _rcm_activity(request, "rcm_attributes"),
        attempt=attempt.number,
    )
    try:
        return _merged_attributes(rows, response)
    except WorkerResponseValidationError:
        # Nothing to splice. The rows reach the gate without attributes and
        # fail there as such, which is bounded and repairable — where raising
        # from inside the worker would escape the loop that exists to fix it.
        return rows


def _merged_attributes(rows: list[dict], response: str) -> list[dict]:
    """Write returned attributes onto the rows that asked for them, by index.

    An entry naming no row, or naming one twice, is not written. That row then
    fails the gate as a row with no attributes — the honest outcome, and one
    the scoped attributes repair can act on. Inventing an attribute here would
    answer for a control this call never classified.
    """

    entries = _first_json_object(response).get("attributes")
    if not isinstance(entries, list):
        raise WorkerResponseValidationError(
            "the attributes response must be a JSON object with an "
            "`attributes` array"
        )
    by_index: dict[int, object] = {}
    for entry in entries:
        if not isinstance(entry, Mapping):
            continue
        try:
            index = int(entry.get("row_index"))
        except (TypeError, ValueError):
            continue
        if "control_attributes" in entry:
            by_index[index] = _plain_json(entry["control_attributes"])
    return [
        row if index not in by_index else {**row, "control_attributes": by_index[index]}
        for index, row in enumerate(rows, start=1)
    ]


def _rcm_document(
    request: WorkerRequest,
    attempt: WorkerAttempt,
    rows: list[dict],
    considered: list[dict] | None = None,
) -> str:
    """Serialize the finished rows, quarantining what will not repair.

    Only on the last attempt. Rows that still fail are set aside with their
    reasons rather than failing the run: the alternative discards every correct
    row in the document, which is how a single unsupported operator used to cost
    thirteen good rows. An empty survivor set is still a failure — there is
    nothing to commit — and the gate reports it.
    """

    extra = {"considered": list(considered)} if considered else {}
    if attempt.number < 1 + _RCM_MAX_REPAIR_ATTEMPTS:
        return json.dumps({"rows": rows, **extra}, ensure_ascii=False)
    accepted, still_failing, _flags = _partition_rcm_rows(rows, request)
    if not accepted or not still_failing:
        return json.dumps({"rows": rows, **extra}, ensure_ascii=False)
    dropped = {failure["index"] for failure in still_failing}
    return json.dumps(
        {
            "rows": [
                row
                for index, row in enumerate(rows, start=1)
                if index not in dropped
            ],
            "quarantined": _quarantined(still_failing),
            **extra,
        },
        ensure_ascii=False,
    )


def _repaired_rcm(
    request: WorkerRequest,
    gateway: ModelGateway,
    attempt: WorkerAttempt,
    user: str,
) -> str:
    """Correct only the rows that failed, at the call whose job each was.

    A row flows forward from wherever it re-enters: repaired at the risks call
    it then goes through controls and attributes again, because both were
    written against a risk that has changed. Repaired at controls it goes
    through attributes. Repaired at attributes it stops there.
    """

    try:
        rows = _parsed_rows(str(attempt.previous_response))
    except WorkerResponseValidationError:
        # The prior draft was rejected by the schema rather than the quality
        # gate — a linked retry from a parent run can start here — so there are
        # no rows to scope to and the whole risk set is re-asked. It is a risks
        # response like any other and flows through the later calls.
        return _redrafted_matrix(
            request,
            gateway,
            attempt,
            user
            + "\n\nThe previous response could not be parsed: "
            + "; ".join(attempt.validation_errors)
            + ". Return the complete JSON object.",
        )
    _, failures, _flags = _partition_rcm_rows(rows, request)
    document_errors = document_level_errors(
        request, [row for row in rows if isinstance(row, Mapping)]
    )
    if not failures and not document_errors:
        # Nothing reproduced. The gate rejected the draft and this pass cannot
        # see why, so the whole matrix is asked again rather than a repair
        # scoped to nothing.
        return _redrafted_matrix(
            request,
            gateway,
            attempt,
            user
            + "\n\nThe previous matrix failed the engagement quality gate: "
            + "; ".join(attempt.validation_errors)
            + ". Return the complete matrix again, correcting every listed "
            "error and preserving every other row unchanged.",
        )
    by_stage = {
        stage: [item for item in failures if item["stage"] == stage]
        for stage, _markers in _STAGE_MARKERS
    }
    repaired = rows

    if by_stage["risks"]:
        response = gateway.complete(
            RCM_RISKS_SYSTEM,
            _scoped_repair_user(
                "RISKS TO CORRECT",
                by_stage["risks"],
                "Each supplied row failed the engagement quality gate for the "
                "listed reasons. Return an object with `rows` containing one "
                "corrected row per supplied row, each carrying its exact "
                "row_index. Correct every listed error and change nothing "
                "else. Rows not supplied here are already accepted and must "
                "not be returned: they are preserved unchanged.",
                keep=_RCM_RISK_FIELDS,
            ),
            _rcm_activity(request, "rcm_risks_repair"),
            attempt=attempt.number,
        )
        try:
            repaired = _repair_scoped_rows(rows, by_stage["risks"], response)
        except WorkerResponseValidationError:
            return response

    # A row whose risk was rewritten needs its control written against the new
    # wording, and a row that failed at the control needs it corrected. One
    # call, scoped to exactly those rows.
    control_scope = _merged_scope(by_stage["risks"], by_stage["controls"])
    if control_scope:
        repaired = _repaired_stage(
            request,
            gateway,
            attempt,
            repaired,
            control_scope,
            system=RCM_CONTROLS_SYSTEM,
            envelope="CONTROLS TO CORRECT",
            worker_kind="rcm_controls_repair",
            merge=_merged_controls,
            instructions=(
                "Return an object with `controls` containing one entry per "
                "supplied row, each carrying its exact row_index and its "
                "corrected control fields. Correct every listed error. Rows "
                "not supplied here are already accepted and must not be "
                "returned."
            ),
            extra=lambda index, row: {
                "risk": str(row.get("risk") or ""),
                "current_control": str(row.get("control") or ""),
            },
        )

    attribute_scope = _merged_scope(
        by_stage["risks"], by_stage["controls"], by_stage["attributes"]
    )
    if document_errors:
        # The matrix is wrong as a whole: no control requirement asserts that
        # recorded values agree. That gate reads attribute requirement text, so
        # the correction is the attributes call's — and it needs every row in
        # view, because the fix is to *add* a requirement and the scoped
        # envelope forbids returning a row it was not given. The earlier calls
        # are never re-asked for a document-level error; where a row also failed
        # on its own terms it was re-asked above, for that.
        for index in range(1, len(repaired) + 1):
            attribute_scope.setdefault(index, []).extend(document_errors)
    pending = [
        {
            "row_index": index,
            "row": _row_without_attributes(repaired[index - 1]),
            "current_attributes": _plain_json(
                repaired[index - 1].get("control_attributes")
            ),
            "errors": errors,
        }
        for index, errors in sorted(attribute_scope.items())
        if index <= len(repaired)
    ]
    return _rcm_document(
        request,
        attempt,
        _repaired_attributes(request, gateway, attempt, repaired, pending),
        _parsed_considered(attempt.previous_response),
    )


#: What the risks call owns, and all a scoped risk repair is shown of a row.
_RCM_RISK_FIELDS = ("operation", "rcm_id", "process", "risk", "risk_rating",
                    "business_cycle")


def _merged_scope(*failure_groups: list[dict]) -> dict[int, list[str]]:
    """Row indices to re-ask, with every reason gathered under each."""

    scope: dict[int, list[str]] = {}
    for group in failure_groups:
        for failure in group:
            scope.setdefault(failure["index"], []).extend(failure["errors"])
    return scope


def _scoped_repair_user(
    envelope: str,
    failures: list[dict],
    instructions: str,
    *,
    keep: tuple[str, ...] | None = None,
) -> str:
    """The scoped repair message: the failing rows, projected, and their errors."""

    return json.dumps(
        {
            envelope: [
                {
                    "row_index": failure["index"],
                    "row": _projected_row(failure["row"], keep),
                    "errors": failure["errors"],
                }
                for failure in failures
            ],
            "INSTRUCTIONS": instructions,
        },
        separators=(",", ":"),
        ensure_ascii=False,
    )


def _projected_row(row: object, keep: tuple[str, ...] | None) -> dict:
    if not isinstance(row, Mapping):
        return {}
    if keep is None:
        return _row_without_attributes(row)
    return {key: _plain_json(row[key]) for key in keep if key in row}


def _repaired_stage(
    request: WorkerRequest,
    gateway: ModelGateway,
    attempt: WorkerAttempt,
    rows: list[dict],
    scope: dict[int, list[str]],
    *,
    system: str,
    envelope: str,
    worker_kind: str,
    merge,
    instructions: str,
    extra,
) -> list[dict]:
    """Re-ask one call for exactly the rows that need it, and splice the answer."""

    pending = [
        {
            "row_index": index,
            **extra(index, rows[index - 1]),
            "errors": errors,
        }
        for index, errors in sorted(scope.items())
        if index <= len(rows)
    ]
    if not pending:
        return rows
    response = gateway.complete(
        system,
        json.dumps(
            {envelope: pending, "INSTRUCTIONS": instructions},
            separators=(",", ":"),
            ensure_ascii=False,
        ),
        _rcm_activity(request, worker_kind),
        attempt=attempt.number,
    )
    try:
        merged = merge(rows, response)
    except WorkerResponseValidationError:
        # The rows keep what they had; the gate reports them again and the
        # quarantine sets aside what will not repair.
        return rows
    asked = set(scope)
    return [
        merged[index - 1] if index in asked else row
        for index, row in enumerate(rows, start=1)
    ]


def _redrafted_matrix(
    request: WorkerRequest,
    gateway: ModelGateway,
    attempt: WorkerAttempt,
    user: str,
) -> str:
    """Re-ask the whole risk set, then flow it through the later two calls."""

    response = gateway.complete(
        RCM_RISKS_SYSTEM,
        user,
        _rcm_activity(request, "rcm_risks_repair"),
        attempt=attempt.number,
    )
    try:
        rows = _parsed_rows(response)
    except WorkerResponseValidationError:
        return response
    considered = _parsed_considered(response)
    rows = _with_controls(request, gateway, attempt, rows)
    return _rcm_document(
        request,
        attempt,
        _with_attributes(request, gateway, attempt, rows),
        considered,
    )


def _row_without_attributes(row: object) -> dict:
    """A row as the attributes call is shown it: everything but its attributes."""

    if not isinstance(row, Mapping):
        return {}
    return {
        key: _plain_json(value)
        for key, value in row.items()
        if key != "control_attributes"
    }


def _repaired_attributes(
    request: WorkerRequest,
    gateway: ModelGateway,
    attempt: WorkerAttempt,
    rows: list[dict],
    pending: list[dict],
) -> list[dict]:
    """Re-ask the attributes call for exactly the rows that need it."""

    if not pending:
        return rows
    response = gateway.complete(
        RCM_ATTRIBUTES_SYSTEM,
        json.dumps(
            {
                "ATTRIBUTES TO CORRECT": pending,
                "TABLES": _table_column_names(request),
                "DOCUMENT TYPES HELD": _plain_json(
                    request.unit_input.get("document_types") or []
                ),
                "ACTIVE ATTRIBUTE TEMPLATE (verbatim)": str(
                    _resolved_item(request, "rcm_attributes_template") or ""
                ),
                "INSTRUCTIONS": (
                    "Return an object with `attributes` containing one entry "
                    "per supplied row, each carrying its exact row_index and "
                    "its corrected control_attributes. Correct every listed "
                    "error. Rows not supplied here are already accepted and "
                    "must not be returned."
                ),
            },
            separators=(",", ":"),
            ensure_ascii=False,
        ),
        _rcm_activity(request, "rcm_attributes_repair"),
        attempt=attempt.number,
    )
    try:
        merged = _merged_attributes(rows, response)
    except WorkerResponseValidationError:
        # The rows keep whatever attributes they had; the gate reports them
        # again, and the quarantine sets aside what will not repair.
        return rows
    scoped = {int(item["row_index"]) for item in pending}
    # Only the rows this call was asked about. A response naming one it was not
    # would otherwise replace attributes the gate already accepted.
    return [
        merged[index - 1] if index in scoped else row
        for index, row in enumerate(rows, start=1)
    ]


RCM_RESPONSE_SCHEMA = WorkerResponseSchema(
    schema_id="planning.rcm.response",
    schema_hash=_sha256_text(
        "rcm-response:v7:first-json-object-with-rows-array-spliced-controls-"
        "resolved-criteria-uncontracted-attributes-quarantine-and-flags"
    ),
    validator=_rcm_response_schema,
)
RCM_WORKER = WorkerDefinition(
    worker_id=RCM_WORKER_ID,
    # Both prompts: the sequence is what decides what reaches the model, so
    # both halves belong in the identity a persisted proposal is reused against.
    prompt_hash=_sha256_text(
        RCM_RISKS_SYSTEM + RCM_CONTROLS_SYSTEM + RCM_ATTRIBUTES_SYSTEM
    ),
    response_schema=RCM_RESPONSE_SCHEMA,
    repair_policy=WorkerRepairPolicy(
        max_repair_attempts=_RCM_MAX_REPAIR_ATTEMPTS,
        guidance_hash=_sha256_text(
            "Repair only the RCM rows that failed, against all of their bounded "
            "errors and current ids; quarantine what will not repair."
        ),
        # Row-scoped repair means the guidance is grouped per row rather than
        # flattened across the document, so a document with several bad rows needs
        # more room than the default before errors start being dropped — and an
        # error the model never sees is one it cannot fix.
        max_validation_errors=20,
        max_guidance_characters=4_000,
    ),
    implementation=run_rcm_worker,
    semantic_validator=validate_rcm_proposal,
)

WORKERS.register(RCM_WORKER)


# --------------------------------------------------------------------------- #
# planning.rcm_revision worker
# --------------------------------------------------------------------------- #
RCM_REVISION_WORKER_ID = "planning.rcm_revision"
#: What a revision may decide about one existing row. The store keeps the same
#: vocabulary (``planning_revision.RCM_DECISIONS``); a worker may not import it.
RCM_REVISION_DECISIONS = ("keep", "revise", "merge", "retire")
#: The fields a revision may rewrite on a row. What a row *says* — never its
#: links, its ownership or its provenance, which are the workbench's.
RCM_REVISION_FIELDS = (
    "process",
    "risk",
    "risk_rating",
    "control",
    "control_type",
    "control_owner",
    "criteria",
)
#: A revised field that changes what the control asserts, and so what its
#: attributes must say.
_RCM_REVISED_CONTROL_FIELDS = frozenset({"control", "control_type"})
_RCM_RATINGS = ("low", "medium", "high", "critical")

RCM_REVISION_SYSTEM = f"""[agent:rcm_revision]
Revise an existing risk and control matrix the way the auditor asked.

You are shown every row in scope, the memorandum the matrix was drawn from, the
cycle's process names, the risks already retired from this matrix, and the
auditor's instruction. Decide something about every row in scope:

- keep: the row stays exactly as it is.
- revise: the row stays under its id and some of what it says changes. Give
  only the fields that change, in `changes`, chosen from process, risk,
  risk_rating (low|medium|high|critical), control, control_type, control_owner
  and criteria.
- merge: another row in scope states the same failure, and survives. Name it
  in `into`; that row must itself be kept or revised. Merge only the same
  failure. Never widen the survivor's risk into a list of what it absorbs: a
  row that lists several failures cannot be tested or reported, and a shorter
  matrix of bundles is worse than a longer one. When the two rows sit in
  different processes, revise the survivor so its control says it operates at
  both points; kept as it is, the absorbed row's place in the cycle is lost. A
  risk that is real but not worth a row of its own is retired, with the reason
  it needs none.
- retire: the row leaves the matrix.

Return an object with:
- summary: one paragraph for the auditor. Say how many rows were in scope and
  how many there will be, and why the rows that leave are the ones that leave.
- decisions: exactly one entry per row in scope, each with rcm_id (copied
  exactly), decision, reason, and `changes` for revise or `into` for merge. A
  row you leave out is an error, not a keep.
- additions: rows the instruction needs that no existing row can become, each
  {{row: {{process, risk, risk_rating, control, control_type, control_owner,
  criteria}}, reason}}. Usually empty. A retired risk comes back only when the
  instruction asks for it.

Rules:
- The instruction decides what changes. Do not improve rows it did not ask
  about: a revision written to look thorough is worse than a small one.
- Every reason is one sentence an auditor can check against the row.
- Choose a revised or added row's process from PROCESS NAMES, spelled exactly.
- A row with tests or findings attached has been relied on. Retire or merge one
  only when the instruction calls for it, and say so in its reason.
{JSON_RULES} {LANGUAGE_RULES}""" + f"\n\n{AUDITOR_INSTRUCTION_RULE}"


def _rcm_revision_rows(request: WorkerRequest) -> list[Mapping[str, Any]]:
    return [
        row for row in _supplied_items(request, "current_rcm") if isinstance(row, Mapping)
    ]


def _rcm_revision_scope(request: WorkerRequest) -> list[str]:
    """The rows this revision must decide about, in matrix order."""

    named = [
        str(value)
        for value in request.unit_input.get("row_ids") or []
        if str(value or "").strip()
    ]
    return named or [str(row.get("id")) for row in _rcm_revision_rows(request)]


def _rcm_revision_user(request: WorkerRequest, attempt: WorkerAttempt) -> str:
    payload: dict[str, Any] = {
        "auditor_instruction": auditor_instruction(request),
        "ROWS IN SCOPE": [_plain_json(row) for row in _rcm_revision_rows(request)],
        "PROCESS NAMES": _rcm_process_names(request),
        "RETIRED RISKS": [
            {key: row.get(key) for key in ("process", "risk", "reason")}
            for row in _supplied_items(request, "retired_rcm")
            if isinstance(row, Mapping)
        ],
        "MEMORANDUM": str(_supplied_items(request, "current_apm")[0])
        if _supplied_items(request, "current_apm")
        else "",
        # What a matrix other than the default covers; absent for the default.
        **_matrix_focus(request),
    }
    if attempt.is_repair:
        payload["PREVIOUS RESPONSE"] = attempt.previous_response or ""
        payload["VALIDATION ERRORS"] = list(attempt.validation_errors)
        payload["REPAIR"] = (
            "Return the whole response again with every listed error fixed and "
            "nothing else changed."
        )
    return json.dumps(payload, separators=(",", ":"), ensure_ascii=False, default=str)


def run_rcm_revision_worker(
    request: WorkerRequest,
    gateway: ModelGateway,
    attempt: WorkerAttempt,
) -> str:
    """Decide about every row in scope, then classify the controls that moved.

    Two calls, for the reason the matrix itself takes three: deciding what the
    matrix should say and stating what a control's attributes are are different
    jobs, and the second already has a registered prompt. It runs only over the
    rows whose control text this revision changed or added — a kept row's
    attributes were classified when it was written.

    A revision that cannot see a row cannot decide about it, so a scope that did
    not fit the declared context fails here, before anything is spent, rather
    than revising the rows that happened to fit.
    """

    supplied = {str(row.get("id")) for row in _rcm_revision_rows(request)}
    scope = _rcm_revision_scope(request)
    unseen = [row_id for row_id in scope if row_id not in supplied]
    if unseen:
        raise WorkerContractError(
            f"{len(unseen)} of {len(scope)} rows in scope did not fit in one "
            "revision's context, and a revision cannot decide about rows it "
            "was not shown. Name fewer rows to revise at once."
        )
    if not auditor_instruction(request):
        raise WorkerContractError("A revision needs an instruction saying what to change.")
    response = gateway.complete(
        RCM_REVISION_SYSTEM,
        _rcm_revision_user(request, attempt),
        _rcm_activity(request, "rcm_revision"),
        attempt=attempt.number,
    )
    try:
        proposal = _first_json_object(response)
    except WorkerResponseValidationError:
        # Handed back verbatim so the registry rejects it and runs the repair.
        return response
    return json.dumps(_with_revision_attributes(request, gateway, attempt, proposal))


def _with_revision_attributes(
    request: WorkerRequest,
    gateway: ModelGateway,
    attempt: WorkerAttempt,
    proposal: dict,
) -> dict:
    """Ask for attributes of the controls this revision rewrote or added."""

    by_id = {str(row.get("id")): row for row in _rcm_revision_rows(request)}
    decisions = proposal.get("decisions")
    additions = proposal.get("additions")
    targets: list[tuple[str, int, dict]] = []
    for index, entry in enumerate(decisions if isinstance(decisions, list) else []):
        if not isinstance(entry, Mapping) or entry.get("decision") != "revise":
            continue
        changes = entry.get("changes")
        if not isinstance(changes, Mapping) or not _RCM_REVISED_CONTROL_FIELDS & set(changes):
            continue
        current = by_id.get(str(entry.get("rcm_id")))
        if current is None:
            continue
        targets.append(("decision", index, {**dict(current), **dict(changes)}))
    for index, entry in enumerate(additions if isinstance(additions, list) else []):
        row = entry.get("row") if isinstance(entry, Mapping) else None
        if isinstance(row, Mapping):
            targets.append(("addition", index, dict(row)))
    if not targets:
        return proposal
    attributed = _with_attributes(
        request, gateway, attempt, [row for _, _, row in targets]
    )
    for (where, index, _row), row in zip(targets, attributed):
        attributes = row.get("control_attributes")
        if not attributes:
            continue
        if where == "decision":
            decisions[index] = {
                **decisions[index],
                "changes": {
                    **dict(decisions[index].get("changes") or {}),
                    "control_attributes": attributes,
                },
            }
        else:
            additions[index] = {
                **additions[index],
                "row": {**dict(additions[index].get("row") or {}), "control_attributes": attributes},
            }
    return proposal


def _revision_attributes(
    value: object, label: str, flags: list[dict]
) -> list[dict] | None:
    """Shape-checked attributes, or ``None`` with the reason flagged.

    Attributes are the second call's classification of a control the first call
    rewrote. One that will not validate is not a reason to throw the revision
    away: the row is committed without them — a revised row keeps the ones it
    had, an added row gets the manual default — and the auditor is told.
    """

    if value in (None, [], ()):
        return None
    try:
        # The proposal reaches the validator frozen (tuples, read-only maps);
        # handed over as it came, every attribute set read as "not an array",
        # and every revised control kept the attributes it had before.
        return cycle_vouching.validate_control_attributes(_plain_json(value))
    except cycle_vouching.CycleSchemaError as error:
        flags.append({"row": label, "message": f"control attributes not applied: {error}"})
        return None


def validate_rcm_revision_proposal(
    proposal: Mapping[str, Any],
    request: WorkerRequest,
) -> Mapping[str, Any]:
    """Hold a revision to deciding about exactly the rows it was shown.

    Completeness is the property that matters: every row in scope has one
    decision, so a row the response forgot is an error rather than a silent
    keep, and a revision can never reach a row it was not shown. A merge must
    land on a row that survives, and every change must be to a field a revision
    may write.
    """

    scope = _rcm_revision_scope(request)
    known = set(scope)
    process_names = set(_rcm_process_names(request))
    process_of = {
        str(row.get("id")): str(row.get("process") or "").strip()
        for row in _rcm_revision_rows(request)
    }
    errors: list[str] = []
    flags: list[dict] = []
    summary = str(proposal.get("summary") or "").strip()
    if not summary:
        errors.append("summary is empty")
    raw_decisions = proposal.get("decisions")
    if not isinstance(raw_decisions, (list, tuple)):
        raise WorkerResponseValidationError("decisions must be a list")
    decided: dict[str, dict] = {}
    for entry in raw_decisions:
        if not isinstance(entry, Mapping):
            errors.append("each decision must be an object")
            continue
        rcm_id = str(entry.get("rcm_id") or "").strip()
        decision = str(entry.get("decision") or "").strip().casefold()
        if rcm_id not in known:
            errors.append(f"decision names row '{rcm_id}', which is not in scope")
            continue
        if rcm_id in decided:
            errors.append(f"row '{rcm_id}' has more than one decision")
            continue
        if decision not in RCM_REVISION_DECISIONS:
            errors.append(
                f"row '{rcm_id}': decision must be one of {', '.join(RCM_REVISION_DECISIONS)}"
            )
            continue
        reason = str(entry.get("reason") or "").strip()
        if decision != "keep" and not reason:
            errors.append(f"row '{rcm_id}': a {decision} needs a reason")
        normalized: dict[str, Any] = {"rcm_id": rcm_id, "decision": decision, "reason": reason}
        if decision == "revise":
            changes = entry.get("changes")
            if not isinstance(changes, Mapping) or not changes:
                errors.append(f"row '{rcm_id}': a revise must say what changes")
                continue
            accepted = _revision_fields(changes, f"row '{rcm_id}'", errors, flags, process_names)
            attributes = _revision_attributes(
                changes.get("control_attributes"), rcm_id, flags
            )
            if attributes is not None:
                accepted["control_attributes"] = attributes
            if not accepted:
                errors.append(f"row '{rcm_id}': a revise changed no field a revision may write")
            normalized["changes"] = accepted
        if decision == "merge":
            normalized["into"] = str(entry.get("into") or "").strip()
        decided[rcm_id] = normalized
    missing = [row_id for row_id in scope if row_id not in decided]
    if missing:
        errors.append(
            f"no decision for {len(missing)} row(s) in scope: {', '.join(missing[:12])}"
        )
    for rcm_id, entry in decided.items():
        if entry["decision"] != "merge":
            continue
        into = entry["into"]
        survivor = decided.get(into)
        if not into or into not in known:
            errors.append(f"row '{rcm_id}': merge must name a row in scope in `into`")
        elif into == rcm_id:
            errors.append(f"row '{rcm_id}' cannot merge into itself")
        elif survivor is not None and survivor["decision"] not in ("keep", "revise"):
            errors.append(
                f"row '{rcm_id}' merges into '{into}', which is not kept or revised"
            )
        elif (
            survivor is not None
            and survivor["decision"] == "keep"
            and process_of.get(rcm_id)
            and process_of.get(into)
            and process_of[rcm_id].casefold() != process_of[into].casefold()
        ):
            # Measured in the 6d spike: two segregation rows, one at the
            # requisition and one at the invoice, merged into a survivor kept
            # word for word, and the invoice point left the matrix unannounced.
            errors.append(
                f"row '{rcm_id}' ({process_of[rcm_id]}) merges into '{into}' "
                f"({process_of[into]}), which is kept as it is: revise '{into}' so "
                f"its control covers both points, or keep '{rcm_id}'"
            )
    additions: list[dict] = []
    raw_additions = proposal.get("additions") or []
    if not isinstance(raw_additions, (list, tuple)):
        errors.append("additions must be a list")
        raw_additions = []
    for index, entry in enumerate(raw_additions, start=1):
        row = entry.get("row") if isinstance(entry, Mapping) else None
        if not isinstance(row, Mapping):
            errors.append(f"addition {index} must carry a row object")
            continue
        label = f"addition {index}"
        accepted = _revision_fields(row, label, errors, flags, process_names)
        for required in ("risk", "control"):
            if not str(accepted.get(required) or "").strip():
                errors.append(f"{label} needs a {required}")
        accepted.setdefault("risk_rating", "medium")
        attributes = _revision_attributes(row.get("control_attributes"), label, flags)
        if attributes is not None:
            accepted["control_attributes"] = attributes
        additions.append({"row": accepted, "reason": str(entry.get("reason") or "").strip()})
    if errors:
        raise WorkerResponseValidationError(errors)
    accepted_proposal: dict[str, Any] = {
        "summary": summary,
        "decisions": [decided[row_id] for row_id in scope],
        "additions": additions,
    }
    if flags:
        accepted_proposal["flags"] = flags
    return accepted_proposal


def _revision_fields(
    values: Mapping[str, Any],
    label: str,
    errors: list[str],
    flags: list[dict],
    process_names: set[str],
) -> dict[str, str]:
    accepted: dict[str, str] = {}
    for key in RCM_REVISION_FIELDS:
        if key not in values:
            continue
        text = str(values.get(key) or "").strip()
        if key == "risk_rating":
            text = text.casefold()
            if text not in _RCM_RATINGS:
                errors.append(f"{label}: risk_rating must be one of {', '.join(_RCM_RATINGS)}")
                continue
        if key in ("risk", "control", "process") and not text:
            errors.append(f"{label}: {key} cannot be blank")
            continue
        accepted[key] = text
    process = accepted.get("process")
    if process and process_names and process not in process_names:
        # Reported, not refused, for the reason ``_process_flags`` gives.
        flags.append({"row": label, "message": f"process '{process}' is not a cycle step"})
    return accepted


RCM_REVISION_RESPONSE_SCHEMA = WorkerResponseSchema(
    schema_id="planning.rcm_revision.response",
    schema_hash=_sha256_text(
        "rcm-revision:v1:summary-decisions-keep-revise-merge-retire-additions"
    ),
    validator=decode_json_response,
)
RCM_REVISION_WORKER = WorkerDefinition(
    worker_id=RCM_REVISION_WORKER_ID,
    prompt_hash=_sha256_text(RCM_REVISION_SYSTEM + RCM_ATTRIBUTES_SYSTEM),
    response_schema=RCM_REVISION_RESPONSE_SCHEMA,
    repair_policy=WorkerRepairPolicy(
        max_repair_attempts=1,
        guidance_hash=_sha256_text(
            "Repair missing or duplicate row decisions, merges onto rows that do "
            "not survive, and fields a revision may not write."
        ),
    ),
    implementation=run_rcm_revision_worker,
    semantic_validator=validate_rcm_revision_proposal,
)

WORKERS.register(RCM_REVISION_WORKER)


# --------------------------------------------------------------------------- #
# planning.apm_revision worker
# --------------------------------------------------------------------------- #
APM_REVISION_WORKER_ID = "planning.apm_revision"
APM_REVISION_SYSTEM = f"""[agent:apm_revision]
Revise an existing audit planning memorandum the way the auditor asked.

You are shown the whole memorandum, the list of its SECTIONS, and the
auditor's instruction. Rewrite only the sections the instruction concerns.

Return an object with:
- summary: one paragraph for the auditor saying what changed and why.
- sections: one entry per section you rewrite, each with heading (copied
  exactly from SECTIONS), markdown (the section's complete new body, without
  its heading line) and reason (one sentence).

Rules:
- A section you do not return is kept exactly as it is. Return only what the
  instruction asks you to change; a revision written to look thorough is worse
  than a small one.
- The body may use ### subheadings, lists and tables, but never a # or ##
  heading: the memorandum's sections are set by its template.
- Keep every fact, figure, citation and placeholder note in a rewritten section
  unless the instruction is about it. Do not invent facts the memorandum does
  not already state.
{JSON_RULES} {LANGUAGE_RULES}""" + f"\n\n{AUDITOR_INSTRUCTION_RULE}"


def _apm_revision_sections(request: WorkerRequest) -> list[str]:
    """The memorandum's section headings, as the binder read them whole."""

    return [
        str(value)
        for value in request.unit_input.get("sections") or []
        if str(value or "").strip()
    ]


def run_apm_revision_worker(
    request: WorkerRequest,
    gateway: ModelGateway,
    attempt: WorkerAttempt,
) -> str:
    if not auditor_instruction(request):
        raise WorkerContractError("A revision needs an instruction saying what to change.")
    payload: dict[str, Any] = {
        "auditor_instruction": auditor_instruction(request),
        "SECTIONS": _apm_revision_sections(request),
        "MEMORANDUM": str(_resolved_item(request, "current_apm") or ""),
    }
    if attempt.is_repair:
        payload["PREVIOUS RESPONSE"] = attempt.previous_response or ""
        payload["VALIDATION ERRORS"] = list(attempt.validation_errors)
        payload["REPAIR"] = (
            "Return the whole response again with every listed error fixed and "
            "nothing else changed."
        )
    activity = dict(request.activity or {})
    activity.setdefault(
        "context_metrics",
        {
            "worker_kind": "apm_revision",
            "total_characters": request.context.supplied_size.characters,
            "estimated_tokens": request.context.supplied_size.estimated_tokens,
            "selected_items": request.context.supplied_size.items,
        },
    )
    return gateway.complete(
        APM_REVISION_SYSTEM,
        json.dumps(payload, separators=(",", ":"), ensure_ascii=False),
        activity,
        attempt=attempt.number,
    )


def validate_apm_revision_proposal(
    proposal: Mapping[str, Any],
    request: WorkerRequest,
) -> Mapping[str, Any]:
    """Hold a revision to the memorandum's own sections and its shape."""

    known = {markdown_sections.heading_key(value): value for value in _apm_revision_sections(request)}
    errors: list[str] = []
    summary = str(proposal.get("summary") or "").strip()
    if not summary:
        errors.append("summary is empty")
    raw = proposal.get("sections")
    if not isinstance(raw, (list, tuple)):
        raise WorkerResponseValidationError("sections must be a list")
    accepted: list[dict] = []
    seen: set[str] = set()
    for entry in raw:
        if not isinstance(entry, Mapping):
            errors.append("each section entry must be an object")
            continue
        key = markdown_sections.heading_key(str(entry.get("heading") or ""))
        if key not in known:
            errors.append(
                f"section '{entry.get('heading')}' is not one of the memorandum's SECTIONS"
            )
            continue
        if key in seen:
            errors.append(f"section '{known[key]}' is rewritten more than once")
            continue
        seen.add(key)
        body = str(entry.get("markdown") or "").strip("\n")
        if not body.strip():
            errors.append(f"section '{known[key]}' has an empty body")
            continue
        if markdown_sections.breaks_structure(body):
            errors.append(
                f"section '{known[key]}' contains a # or ## heading; use ### "
                "inside a section"
            )
            continue
        accepted.append(
            {
                "heading": known[key],
                "markdown": body,
                "reason": str(entry.get("reason") or "").strip(),
            }
        )
    if errors:
        raise WorkerResponseValidationError(errors)
    return {"summary": summary, "sections": accepted}


APM_REVISION_RESPONSE_SCHEMA = WorkerResponseSchema(
    schema_id="planning.apm_revision.response",
    schema_hash=_sha256_text("apm-revision:v1:summary-section-replacements"),
    validator=decode_json_response,
)
APM_REVISION_WORKER = WorkerDefinition(
    worker_id=APM_REVISION_WORKER_ID,
    prompt_hash=_sha256_text(APM_REVISION_SYSTEM),
    response_schema=APM_REVISION_RESPONSE_SCHEMA,
    repair_policy=WorkerRepairPolicy(
        max_repair_attempts=1,
        guidance_hash=_sha256_text(
            "Repair unknown or repeated section headings, empty bodies, and "
            "bodies that start a section of their own."
        ),
    ),
    implementation=run_apm_revision_worker,
    semantic_validator=validate_apm_revision_proposal,
)

WORKERS.register(APM_REVISION_WORKER)


# --------------------------------------------------------------------------- #
# planning.context worker (P7A.2)
# --------------------------------------------------------------------------- #
PLANNING_CONTEXT_WORKER_ID = "planning.context"
PLANNING_CONTEXT_SYSTEM = f"""[agent:document_context]
Extract planning facts only from the included engagement documents.
Return an object with `context`, containing only supported fields that are
grounded in the documents: objective, entity, period, scope, materiality,
key_contacts, and background_notes. Every supplied context value must be a
string; format multiple key contacts as one newline-separated string. Omit fields that the documents do not
support; do not turn policy requirements into claims about actual control
operation. Where AUDITOR INSTRUCTION states the engagement's scope, objective
or period ("sections 4, 5 and 7 only", "exclude settlement"), it decides those
fields: write them as the auditor stated them, and say in background_notes
where the documents describe something wider. {JSON_RULES} {LANGUAGE_RULES}""" + f"\n\n{AUDITOR_INSTRUCTION_RULE}"

PLANNING_CONTEXT_CURRENT_SOURCE_ID = "current_planning_context"
PLANNING_CONTEXT_DOCUMENT_SOURCE_ID = "planning_documents"
PLANNING_CONTEXT_FIELDS = (
    "objective",
    "entity",
    "period",
    "scope",
    "materiality",
    "key_contacts",
    "background_notes",
)
# The labelled facts the document-analysis contract emits, mapped to the
# planning fields they populate. Recovery is deliberately narrow: only these
# exact labels are accepted, never inferred from prose.
_PLANNING_CONTEXT_LABELS = {
    "objective": "objective",
    "entity": "entity",
    "period": "period",
    "scope": "scope",
    "materiality": "materiality",
    "key contacts": "key_contacts",
    "background notes": "background_notes",
}
_LABELLED_FACT = re.compile(r"^\s*[-*]?\s*\*\*([^*]+?):\*\*\s*(.+?)\s*$")


def _planning_context_response_schema(response: str) -> Mapping[str, Any]:
    payload = decode_json_response(response)
    if not isinstance(payload, dict):
        raise WorkerResponseValidationError("the response must be a JSON object")
    context = payload.get("context")
    if context is None:
        # Some providers flatten the requested object wrapper while still
        # returning correctly grounded fields. Normalize that harmless shape
        # drift instead of discarding useful planning context.
        context = {
            key: value
            for key, value in payload.items()
            if key in PLANNING_CONTEXT_FIELDS and isinstance(value, str)
        }
    if not isinstance(context, dict):
        raise WorkerResponseValidationError("`context` must be an object")
    for key, value in context.items():
        if key in PLANNING_CONTEXT_FIELDS and not isinstance(value, str):
            raise WorkerResponseValidationError(f"context.{key} must be a string")
    return {"context": context}


def _recovered_labelled_facts(request: WorkerRequest) -> dict[str, str]:
    """Recover labelled planning facts from the supplied document material.

    Deliberately narrow: only the labelled fields the document-analysis contract
    emits are accepted, and prose is never interpreted. This protects the
    planning chain when synthesis returns valid JSON with an empty context.
    """
    recovered: dict[str, str] = {}
    for content in _supplied_items(request, PLANNING_CONTEXT_DOCUMENT_SOURCE_ID):
        for line in str(content or "").splitlines():
            match = _LABELLED_FACT.match(line)
            if not match:
                continue
            label = re.sub(r"\s+", " ", match.group(1).strip().casefold())
            key = _PLANNING_CONTEXT_LABELS.get(label)
            value = match.group(2).strip()
            if key and value and key not in recovered:
                recovered[key] = value
    return recovered


def validate_planning_context_proposal(
    proposal: Mapping[str, Any],
    request: WorkerRequest,
) -> Mapping[str, Any]:
    """Keep only grounded, non-empty declared fields; recover labelled facts.

    A syntactically valid response with no usable field is not repaired by asking
    again: the labelled facts already present in the supplied summaries are the
    better answer and cost nothing. Only when neither the model nor those labels
    yield a field is this a contract violation the model can be told to fix.
    """
    raw = proposal.get("context")
    if not isinstance(raw, Mapping):
        raise WorkerResponseValidationError("context must be an object")
    context = {
        key: str(value).strip()
        for key, value in raw.items()
        if key in PLANNING_CONTEXT_FIELDS and str(value or "").strip()
    }
    if context:
        return {"context": context}
    recovered = _recovered_labelled_facts(request)
    if recovered:
        return {"context": recovered, "recovered_from_labelled_facts": True}
    raise WorkerResponseValidationError(
        "context must contain at least one field grounded in the supplied "
        f"documents; supported fields are {', '.join(PLANNING_CONTEXT_FIELDS)}"
    )


def run_planning_context_worker(
    request: WorkerRequest,
    gateway: ModelGateway,
    attempt: WorkerAttempt,
) -> str:
    """Transform only the supplied bundle into one budgeted model request."""
    current = _supplied_items(request, PLANNING_CONTEXT_CURRENT_SOURCE_ID)
    documents = _supplied_items(request, PLANNING_CONTEXT_DOCUMENT_SOURCE_ID)
    risk_extract = _supplied_items(request, "risk_extract")
    if not documents:
        raise WorkerContractError(
            "Planning-context synthesis requires at least one supplied document."
        )
    instruction = auditor_instruction(request)
    user = (
        (f"AUDITOR INSTRUCTION:\n{instruction}\n\n" if instruction else "")
        + (
            "RISK ASSESSMENT EXTRACT (from annual audit plan):\n"
            f"{json.dumps(risk_extract[0], default=str)}\n\n"
            if risk_extract
            else ""
        )
        + "CURRENT PLANNING CONTEXT:\n"
        f"{json.dumps(current[0] if current else {}, default=str)}\n\n"
        "INCLUDED DOCUMENT CONTENT:\n"
        f"{json.dumps(list(documents), default=str)}"
    )
    if attempt.is_repair:
        user += (
            "\n\nYour previous response could not be used: "
            + "; ".join(attempt.validation_errors)
            + ". Return a corrected object with a non-empty `context` grounded "
            "only in the supplied documents."
        )
    activity = dict(request.activity)
    activity.setdefault(
        "context_metrics",
        {
            "worker_kind": "planning_context",
            "total_characters": request.context.supplied_size.characters,
            "estimated_tokens": request.context.supplied_size.estimated_tokens,
            "selected_items": request.context.supplied_size.items,
        },
    )
    return gateway.complete(
        PLANNING_CONTEXT_SYSTEM,
        user,
        activity,
        attempt=attempt.number,
    )


PLANNING_CONTEXT_RESPONSE_SCHEMA = WorkerResponseSchema(
    schema_id="planning.context.response",
    schema_hash=_sha256_text("planning-context-response:json-object-with-context"),
    validator=_planning_context_response_schema,
)
PLANNING_CONTEXT_WORKER = WorkerDefinition(
    worker_id=PLANNING_CONTEXT_WORKER_ID,
    prompt_hash=_sha256_text(PLANNING_CONTEXT_SYSTEM),
    response_schema=PLANNING_CONTEXT_RESPONSE_SCHEMA,
    repair_policy=WorkerRepairPolicy(
        max_repair_attempts=1,
        guidance_hash=_sha256_text(
            "Repair planning-context synthesis against the supplied documents."
        ),
    ),
    implementation=run_planning_context_worker,
    semantic_validator=validate_planning_context_proposal,
)

WORKERS.register(PLANNING_CONTEXT_WORKER)


# --------------------------------------------------------------------------- #
# planning.cycle worker (step 5 of docs/rcm-generation-redesign.md)
# --------------------------------------------------------------------------- #
CYCLE_WORKER_ID = "planning.cycle"
CYCLE_SYSTEM = f"""[agent:planning_cycle]
Design the cycle this engagement audits: the steps of the process, the
documents and tables that record each step, and the rules that link those
documents to each other.

PART ONE — THE STEPS

Name the steps of the process as the audit planning memorandum names them, in
the order it gives them. The memorandum's process flow is the source; do not
invent a step it does not describe, and do not merge two it separates.

- `name` is the cycle as a whole, in the entity's own words where the
  memorandum gives them ("Procure-to-pay", "Treasury dealing and settlement").
- Each step has `name`, `roles`, `populations`, `themes` and `data_steps`.
- Every name — the cycle's, each step's, the cross-cutting bucket's — is a
  label of at most {planning_cycle.MAX_CYCLE_NAME_CHARACTERS} characters,
  not the memorandum's sentence. Keep the memorandum's own wording where it
  fits and shorten to the action and its object where it does not ("Finance
  prepares and releases voucher"), keeping the order of the steps and what
  separates one from the next.
- `roles` are the document types that record the step, chosen from DOCUMENT
  TYPES HELD and spelled exactly as listed. A role's `name` is a short
  lowercase identifier for the document position it fills in the cycle
  (`requisition`, `order`, `receipt`, `invoice`), and is not the type id
  repeated. **A role is a document, not a step.** When several steps are
  signatures, reviews, or approvals on the same physical form (for example,
  raising, verifying, and financially approving one purchase requisition, or
  executing and capturing one deal ticket), **reuse the same role name** across
  those steps — optionally listing `"fields": [...]` on a step to name the
  fields or signature block that step owns — rather than inventing alias roles
  for the same document type or joining a document to itself. Do not declare
  multiple `cardinality: "one"` roles for the same document type. A role may
  say `"cardinality": "many"` where one transaction carries several records of
  it (several confirmations or ledger entries for one deal), and
  `"required": false` where a transaction may lawfully have none; both are one
  record, required, when omitted. A step no held document type records has no
  roles; say so by leaving the list empty rather than by naming a type the
  engagement lacks.
- `populations` are the tables whose rows *are* that step, chosen from TABLES
  and spelled exactly. Where a step's records live on another step's table,
  give that table with the `columns` that hold them. A step with no table has
  an empty list.
- Flag `anchor: true` on the one population a test of this cycle would start
  from — the table whose rows are the transactions being vouched. Exactly one
  population in the whole cycle carries it, wherever any step has one.
- `themes` assigns each entry of PLANNED RISK THEMES to the one step that
  answers it, copied verbatim. A theme that belongs to no single step goes to
  `cross_cutting`. Every theme is placed exactly once.
- `cross_cutting` is one bucket for what runs across the cycle rather than
  within a step — override, monitoring, segregation. Give it a `name` and its
  `themes`.

DATA STEPS, where supplied, lists every dated step the tables record, in the
order the data puts them, each with an `id` and the columns that record it.
Give each step `data_steps`: the ids of the data steps that are this step. Local
code writes those columns into the step's populations, so a step you give
`data_steps` needs no `columns` of its own. A step the data records nowhere —
a check made on paper, a referral, an outcome with no date — gets an empty
`data_steps`; that is worth knowing, not a gap to fill with a column that
records something else.

Where EXISTING STEP NAMES or EXISTING PROCESS NAMES describe a step you are
naming, reuse that wording exactly: the matrix's rows are grouped by it, and
renaming a step it already uses orphans them.

PART TWO — THE RULES

Where DOCUMENT SCHEMAS are supplied, they state the fields every record of
each held type carries. Return `rules`: how the documents your roles name
relate, as rules an auditor reviews and approves before any test runs on them.
Rules name roles — the positions you declared on the steps — never document
types, and only roles whose type has a schema. With no schemas supplied, omit
`rules`.

`anchor` is where a cycle test starts from a population row: the anchor
population's rows are vouched to one role. Give the `role`, that role's
identifier `field`, and the `column` of the anchor population's table whose
values carry the same identifier. The column is a column of that table as
TABLES spells it — not the document field name repeated, which names nothing in
the accounting records and would match no row.

`join_keys` say which document reaches which. Each names a field on one role
that should equal a field on another. **Only ever an identifier field** — a
reference that could tie two documents together. Never join on an amount or a
date: two records sharing a value there is a coincidence, not a link, and
joining on one would fuse unrelated transactions. Every role must be reachable
from the anchor's role through join keys. A role whose type carries no
identifier field that could reach it goes under `unreachable` as
{{"role", "reason"}}; the step keeps the role, and the rules leave it out.

`assertions` say what must then agree once the documents are linked. These are
the audit tests: an amount that must match, a date that must not follow
another, an approval that must be present. Give an assertion a `right` operand
when two fields must agree, and null when a field must merely be stated. Its
`requirement` says what the fields must show, in the terms a control is
written in — "the confirmation states the notional the deal booked" — and not
how to compare them: whether two values agree is settled later, against the
values themselves, by a reader that can see one document prints an amount with
its currency and another without. A join key shows that two records refer to
each other; it never shows that what they state agrees, so never write an
assertion over the two fields a join key already links.

FIELD PAIRS were found from the schemas alone: two fields on documents of
different types with the same value type whose names are the same or share a
word. Their sides name document types; once your roles are placed, each side
is the role that type fills (the last one in cycle order, where a type fills
several). Each pair becomes an assertion under its own id unless you decline
it in `declined_pairs` as {{"id", "reason"}}.

Decline a pair only when its two fields describe different things: an address
and a name, a contact person and the organisation, the status of one document
and the status of another. Never decline a pair because its values may
legitimately differ. Two fields describing the same thing — a quantity ordered
and a quantity received, a notional booked and a notional confirmed, an amount
billed and an amount paid — are what a comparison is for, partial deliveries,
part payments and amendments included: a difference is what the auditor has to
see and have explained, and declining the pair hides it. You may write an
assertion over a pair's two fields to state its requirement better; it then
replaces the pair, so do not also decline it. A pair you do not mention is
kept.

UNPAIRED FIELDS are the amount, number and date fields that no pair connects to
some other type; `no_pair_with` names those types. Names do not find two fields
that call one value different things — a principal and an amount, a rate and a
price. For each, decide whether it states the same value as a field on another
linked role, and where it does, write that assertion yourself. Where two dates
must fall in an order rather than be equal, say so in the requirement.

Propose only what the fields support. A rule naming a field a type does not
carry cannot run, and a plausible rule that never runs is worse than an absent
one — it reads as a passing test. Keep the ruleset concise: a ruleset may hold
at most {cycle_rulesets.MAX_ASSERTIONS} assertions (transitive field-pair
comparisons along the flow order are automatically folded into implied pairs,
so focus on the assertions that genuinely test controls). Give every join key
and assertion a short lower_snake_case `id` (letters, digits and underscores,
starting with a letter) and a one-sentence `rationale` saying why it holds; the
rationale is what the approver reads.

Return {{"name", "steps", "cross_cutting", "rules"}} where
  rules = {{"anchor": {{"role", "field", "column"}},
           "join_keys": [{{"id", "left": {{"role", "field"}},
                          "right": {{"role", "field"}}, "rationale"}}],
           "assertions": [{{"id", "label", "left": {{"role", "field"}},
                           "right": {{"role", "field"}} or null,
                           "requirement", "rationale"}}],
           "declined_pairs": [{{"id", "reason"}}],
           "unreachable": [{{"role", "reason"}}]}}
omitting declined_pairs and unreachable where there are none.

You are describing the process and how its records relate, not assessing it.
No risks, no controls, no judgement about whether a step is adequately covered.
{JSON_RULES}
Where AUDITOR INSTRUCTION includes or excludes part of the process ("stop at
confirmation", "settlement is out of scope"), the steps follow it: a step it
excludes is not a step.""" + f"\n\n{AUDITOR_INSTRUCTION_RULE}" + LANGUAGE_RULES

CYCLE_PLANNING_SOURCE_ID = "planning_context"
CYCLE_CURRENT_APM_SOURCE_ID = "current_apm"
CYCLE_SCHEMA_SOURCE_ID = "cycle_schemas"


def _cycle_response_schema(response: str) -> Mapping[str, Any]:
    payload = decode_json_response(response)
    if not isinstance(payload, Mapping):
        raise WorkerResponseValidationError("the cycle response is not an object")
    steps = payload.get("steps")
    if not isinstance(steps, (list, tuple)):
        raise WorkerResponseValidationError("the cycle response carries no steps")
    shaped = {
        "name": str(payload.get("name") or ""),
        "steps": [_plain_json(step) for step in steps],
        "cross_cutting": _plain_json(payload.get("cross_cutting")),
    }
    # Parsed by the semantic validator, which alone knows whether schemas were
    # supplied and so whether rules are owed.
    if payload.get("rules") is not None:
        shaped["rules"] = _plain_json(payload.get("rules"))
    return shaped


def _cycle_allowed_values(request: WorkerRequest) -> tuple[list[str], list[str]]:
    """The document types and tables this call may name, in the order supplied."""

    types = [
        str(entry.get("document_type") or "")
        for entry in request.unit_input.get("document_types") or []
        if isinstance(entry, Mapping) and entry.get("document_type")
    ]
    tables = [entry["table"] for entry in _table_column_names(request)]
    return types, tables


def _cycle_schemas(request: WorkerRequest) -> list[dict]:
    """The induced schemas of the held types, or none before any exists.

    Read by the prompt and the validator through this one accessor, so rules
    are judged against exactly the vocabulary they were written in. Limited to
    the types the turn may name a role for: a schema of a type it was not
    offered is a vocabulary no role can use.
    """

    try:
        item = _resolved_item(request, CYCLE_SCHEMA_SOURCE_ID)
    except WorkerContractError:
        return []
    schemas = item.get("schemas") if isinstance(item, Mapping) else item
    held, _tables = _cycle_allowed_values(request)
    return [
        _plain_json(schema)
        for schema in schemas or []
        if isinstance(schema, Mapping) and str(schema.get("document_type")) in held
    ]


def _cycle_field_pairs(request: WorkerRequest) -> dict:
    """Field pairs between the held types, proposed before any role is placed."""

    schemas = _cycle_schemas(request)
    if len(schemas) < 2:
        return {"pairs": [], "omitted": 0, "unpaired": []}
    positions = cycle_rules.type_positions(
        [str(schema.get("document_type")) for schema in schemas]
    )
    found = cycle_field_pairs.candidates(schemas, positions)
    return {
        **found,
        "unpaired": cycle_field_pairs.unpaired_fields(
            schemas, positions, found["pairs"]
        ),
    }


def _cycle_placed_themes(cycle: Mapping[str, Any]) -> list[str]:
    placed = [
        str(theme)
        for step in cycle.get("steps") or []
        if isinstance(step, Mapping)
        for theme in step.get("themes") or []
    ]
    cross = cycle.get("cross_cutting")
    if isinstance(cross, Mapping):
        placed.extend(str(theme) for theme in cross.get("themes") or [])
    return placed


def _cycle_with_unplaced_themes(
    cycle: dict[str, Any],
    planned: list[str],
) -> dict[str, Any]:
    """Assign a theme the response left out to the cross-cutting bucket.

    Locally rather than by refusing the response: a theme nobody claimed is a
    theme no step owns, which is what the cross-cutting bucket is for, and
    spending the one repair on re-deriving a whole shape to move one string
    would be paying the largest available price for the smallest defect. A
    theme placed *twice* is refused instead — that is a contradiction the
    model has to resolve, not an omission local code can settle.
    """
    placed = {theme.casefold() for theme in _cycle_placed_themes(cycle)}
    missing = [theme for theme in planned if theme.casefold() not in placed]
    if not missing:
        return cycle
    cross = dict(cycle.get("cross_cutting") or {})
    cross.setdefault("name", "Cross-cutting")
    cross["themes"] = [*(cross.get("themes") or []), *missing]
    return {**cycle, "cross_cutting": cross}


def _anchor_population(shape: Mapping[str, Any]) -> Mapping[str, Any] | None:
    for step in shape.get("steps") or []:
        for population in step.get("populations") or []:
            if population.get("anchor"):
                return population
    return None


def _validate_cycle_rules(
    shape: Mapping[str, Any], raw_rules: object, request: WorkerRequest
) -> dict[str, Any] | None:
    """Check the rules half of a design against the shape it was written with.

    Returns the rules in the shape the ruleset store keeps — roles included,
    read off the steps — or ``None`` where no rules are owed: no schema
    supplied, no role whose type has one, or no population a test could start
    from. Everything that used to be ``tests.cycle_linkage``'s gate is here
    except coverage, which needs a requirement and is answered when that
    requirement's test is written.
    """

    schemas = _cycle_schemas(request)
    by_type = {
        str(schema.get("document_type")): {
            str(field.get("name")): field for field in schema.get("fields") or []
        }
        for schema in schemas
    }
    # A role several steps share is one document. ``validate_cycle_shape``
    # has already refused a shared role whose steps disagree on its type,
    # cardinality or requirement, and copied what any step stated onto every
    # occurrence, so the first occurrence speaks for all of them.
    declared_by_name: dict[str, dict[str, Any]] = {}
    for step in shape.get("steps") or []:
        for role in step.get("roles") or []:
            name = str(role["name"])
            declared_by_name.setdefault(name, {
                "name": name,
                "document_type": role["document_type"],
                "cardinality": str(role.get("cardinality") or "one"),
                "required": bool(role.get("required", True)),
            })
    declared = list(declared_by_name.values())
    schema_roles = [role for role in declared if role["document_type"] in by_type]
    anchor_population = _anchor_population(shape)
    has_population = any(step.get("populations") for step in shape.get("steps") or [])
    if not schema_roles or not has_population:
        return None
    if anchor_population is None:
        raise WorkerResponseValidationError(
            "No population is flagged anchor: true. The rules start from the "
            "anchor population's rows, so flag the one table whose rows are "
            "the transactions being vouched."
        )
    if raw_rules is None:
        raise WorkerResponseValidationError(
            "DOCUMENT SCHEMAS were supplied and the response has no rules. "
            "Return rules: the anchor, the join keys and the assertions that "
            "link the documents your roles name."
        )
    rules = cycle_rules.parse_rules(raw_rules)
    declared_names = set(declared_by_name)
    problems: list[str] = []
    unreachable: dict[str, str] = {}
    for item in rules["unreachable"]:
        name = item["role"]
        if name not in declared_names:
            problems.append(f"Unreachable role '{name}' is not a role of any step.")
        elif not item["reason"]:
            problems.append(f"Unreachable role '{name}' states no reason.")
        else:
            unreachable[name] = item["reason"]
    if problems:
        raise WorkerResponseValidationError(problems)
    roles = [
        dict(role)
        for role in schema_roles
        if role["name"] not in unreachable
    ]
    if not roles:
        # Every role was declared unreachable: the documents cannot be linked,
        # which is a finding about the evidence rather than a defect to repair.
        return {"roles": [], "unreachable": rules["unreachable"]}
    cycle_rules.refuse_duplicate_one_roles(roles)
    role_types = {role["name"]: role["document_type"] for role in roles}
    cycle_rules.refuse_malformed_ids(rules)
    cycle_rules.check_fields(rules, role_types, by_type)
    table = str(anchor_population.get("table") or "")
    columns = next(
        (entry["columns"] for entry in _table_column_names(request) if entry["table"] == table),
        [],
    )
    if not anchor_population.get("columns") and rules["anchor"]["column"] not in columns:
        raise WorkerResponseValidationError(
            f"rules.anchor.column is '{rules['anchor']['column']}', which is not a "
            f"column of the anchor population '{table}'; its columns are: "
            f"{', '.join(columns) or 'none supplied'}."
        )
    cycle_rules.require_every_role_reachable(rules, role_types)
    candidates = _cycle_field_pairs(request)
    rules = cycle_rules.apply_field_pairs(
        rules,
        pairs=cycle_rules.bind_pairs(candidates["pairs"], roles),
        supplied_ids={pair["id"] for pair in candidates["pairs"]},
        schemas=schemas,
        roles=roles,
    )
    if len(rules["assertions"]) > cycle_rulesets.MAX_ASSERTIONS:
        raise WorkerResponseValidationError(
            f"The cycle ruleset contains {len(rules['assertions'])} assertions, "
            f"exceeding the maximum of {cycle_rulesets.MAX_ASSERTIONS}. Drop "
            "redundant assertions or decline field pairs that do not test "
            "distinct controls."
        )
    return {
        "cycle_label": str(shape.get("name") or ""),
        "roles": roles,
        "anchor": dict(rules["anchor"]),
        "join_keys": rules["join_keys"],
        "assertions": rules["assertions"],
        "declined_pairs": rules["declined_pairs"],
        "implied_pairs": rules.get("implied_pairs") or [],
        "unreachable": rules["unreachable"],
    }


def validate_cycle_proposal(
    proposal: Mapping[str, Any],
    request: WorkerRequest,
) -> Mapping[str, Any]:
    """Gate one proposed cycle design against the vocabularies it was given.

    The structural rules of the shape are :func:`planning_cycle.validate_cycle_shape`,
    which is also what the commit and every auditor edit run through — checked
    here against the *supplied* lists rather than against a workspace this
    worker must not reach, so a shape that passes here is a shape the workspace
    will store. Then the rules, against the schemas and the roles the shape
    just declared: the same turn placed both, so a rule naming a role the shape
    lacks is a contradiction within one response, and costs one repair.
    """
    planned = [
        str(theme) for theme in request.unit_input.get("risk_themes") or [] if theme
    ]
    raw_rules = proposal.get("rules")
    cycle = _cycle_with_unplaced_themes(
        {key: value for key, value in dict(proposal).items() if key != "rules"},
        planned,
    )
    supplied = list(request.unit_input.get("data_steps") or [])
    cycle, unknown = planning_cycle.expand_data_steps(cycle, supplied)
    if unknown:
        raise WorkerResponseValidationError(
            f"data_steps names {', '.join(sorted(set(unknown)))}, which DATA STEPS "
            f"does not list; choose from: {', '.join(str(s['id']) for s in supplied) or 'none'}."
        )
    allowed_types, allowed_tables = _cycle_allowed_values(request)
    try:
        shape = planning_cycle.validate_cycle_shape(
            cycle,
            allowed_types=set(allowed_types),
            base_tables=set(allowed_tables),
        )
    except planning_cycle.CycleShapeError as error:
        raise WorkerResponseValidationError(str(error)) from error
    rules = _validate_cycle_rules(shape, raw_rules, request)
    return {**shape, **({"rules": rules} if rules is not None else {})}


def _matrix_focus(request: WorkerRequest) -> dict:
    """What a matrix other than the default covers (framework 4f), stated to
    the turn that drafts its cycle or its rows; empty for the default, whose
    message is what it always was."""

    focus = request.unit_input.get("matrix_focus")
    if not isinstance(focus, Mapping) or not str(focus.get("title") or "").strip():
        return {}
    return {
        "MATRIX FOCUS": {
            "title": str(focus.get("title") or ""),
            "description": str(focus.get("description") or ""),
            "rule": (
                "This matrix covers only the part of the engagement its title and "
                "description name; the engagement's main matrix covers the rest. "
                "Draft for that part alone, reading the memorandum for what it says "
                "about it, and leave out what belongs elsewhere."
            ),
        }
    }


def _cycle_user(request: WorkerRequest) -> str:
    instruction = auditor_instruction(request)
    schemas = _cycle_schemas(request)
    pairs = _cycle_field_pairs(request) if schemas else {"pairs": [], "unpaired": []}

    def typed(side: Mapping[str, Any]) -> dict:
        return {"document_type": side.get("role"), "field": side.get("field")}

    return json.dumps(
        {
            **({"AUDITOR INSTRUCTION": instruction} if instruction else {}),
            **_matrix_focus(request),
            "REVISED APM": str(_resolved_item(request, CYCLE_CURRENT_APM_SOURCE_ID) or ""),
            "PLANNED RISK THEMES": [
                str(theme) for theme in request.unit_input.get("risk_themes") or []
            ],
            "DOCUMENT TYPES HELD": _plain_json(
                request.unit_input.get("document_types") or []
            ),
            "TABLES": _table_column_names(request),
            "TABLE JOINS ALREADY INFERRED": _plain_json(
                request.unit_input.get("joins") or []
            ),
            **(
                {"DATA STEPS": _plain_json(request.unit_input.get("data_steps"))}
                if request.unit_input.get("data_steps")
                else {}
            ),
            "EXISTING STEP NAMES": [
                str(name) for name in request.unit_input.get("existing_steps") or []
            ],
            "EXISTING PROCESS NAMES": [
                str(name) for name in request.unit_input.get("existing_processes") or []
            ],
            **({"DOCUMENT SCHEMAS": schemas} if schemas else {}),
            **(
                {
                    "FIELD PAIRS": [
                        {
                            "id": pair["id"],
                            "left": typed(pair["left"]),
                            "right": typed(pair["right"]),
                            "basis": pair["basis"],
                            **({"shared_words": pair["words"]} if pair["words"] else {}),
                        }
                        for pair in pairs["pairs"]
                    ]
                }
                if pairs["pairs"]
                else {}
            ),
            **(
                {
                    "UNPAIRED FIELDS": [
                        {
                            "document_type": item["role"],
                            "field": item["field"],
                            "value_type": item["value_type"],
                            "label": item["label"],
                            "no_pair_with": item["no_pair_with"],
                        }
                        for item in pairs["unpaired"]
                    ]
                }
                if pairs["unpaired"]
                else {}
            ),
            "RESOLVED CONTEXT": _context_from_sources(
                request, CYCLE_PLANNING_SOURCE_ID
            ),
        },
        separators=(",", ":"),
        ensure_ascii=False,
    )


def run_cycle_worker(
    request: WorkerRequest,
    gateway: ModelGateway,
    attempt: WorkerAttempt,
) -> str:
    """Transform the supplied bundle into one structured cycle design."""

    user = _cycle_user(request)
    if attempt.is_repair:
        if attempt.previous_response:
            user += "\n\nPREVIOUS CYCLE DRAFT:\n" + attempt.previous_response
        user += (
            "\n\nThe previous cycle draft failed the engagement quality gate: "
            + "; ".join(attempt.validation_errors)
            + ". Return the complete corrected cycle, steps and rules, keeping "
            "what did not fail."
        )
    return gateway.complete(
        CYCLE_SYSTEM,
        user,
        _rcm_activity(request, "planning_cycle"),
        attempt=attempt.number,
    )


CYCLE_RESPONSE_SCHEMA = WorkerResponseSchema(
    schema_id="planning.cycle.response",
    schema_hash=_sha256_text(
        "cycle-response:v2:name-steps-roles-populations-themes-rules"
    ),
    validator=_cycle_response_schema,
)
CYCLE_WORKER = WorkerDefinition(
    worker_id=CYCLE_WORKER_ID,
    prompt_hash=_sha256_text(CYCLE_SYSTEM),
    response_schema=CYCLE_RESPONSE_SCHEMA,
    # Two, as the linkage turn it absorbed had: the response now carries a
    # review of the field pairs and the rules beside the steps, and each check
    # it can fail names its own repair.
    repair_policy=WorkerRepairPolicy(
        max_repair_attempts=2,
        guidance_hash=_sha256_text(
            "Repair a cycle design against the supplied types, tables, themes "
            "and schemas."
        ),
    ),
    implementation=run_cycle_worker,
    semantic_validator=validate_cycle_proposal,
)

WORKERS.register(CYCLE_WORKER)



__all__ = [
    "APM_RESPONSE_SCHEMA",
    "APM_SYSTEM",
    "APM_WORKER",
    "APM_WORKER_ID",
    "CYCLE_RESPONSE_SCHEMA",
    "CYCLE_SYSTEM",
    "CYCLE_WORKER",
    "CYCLE_WORKER_ID",
    "PLANNING_CONTEXT_FIELDS",
    "PLANNING_CONTEXT_RESPONSE_SCHEMA",
    "PLANNING_CONTEXT_SYSTEM",
    "PLANNING_CONTEXT_WORKER",
    "PLANNING_CONTEXT_WORKER_ID",
    "RCM_RESPONSE_SCHEMA",
    "RCM_ATTRIBUTES_SYSTEM",
    "RCM_CONTROLS_SYSTEM",
    "RCM_RISKS_SYSTEM",
    "RCM_WORKER",
    "RCM_WORKER_ID",
    "run_apm_worker",
    "run_cycle_worker",
    "run_planning_context_worker",
    "run_rcm_worker",
    "validate_apm_proposal",
    "validate_cycle_proposal",
    "validate_planning_context_proposal",
    "validate_rcm_proposal",
]
