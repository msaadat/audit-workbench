"""Registered model worker for scoping a checklist.

A checklist is a requirement register answered one instance at a time; the
register may hold a regulation's, a policy's or a contract's requirements, or
ones typed in by hand. One turn reads a fixed batch of its requirements and
decides, for each, whether it can be checked against one instance — one
outsourcing arrangement, one contract, one case — and if so writes the
question an auditor answers for that instance and what to inspect. A
requirement about the entity as a whole is left out with a reason. The
decisions fill the register's review scope column; the register keeps every
requirement.

The worker owns its prompt, the bundle-to-message transformation, and the part
of the contract the supplied context decides: exactly one decision for every
requirement it was given, and none for one it was not.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any

from ..prompts import JSON_RULES, LANGUAGE_RULES
from ..runtime.model_gateway import ModelGateway
from .model import (
    AUDITOR_INSTRUCTION_RULE,
    WORKERS,
    WorkerAttempt,
    WorkerDefinition,
    WorkerRepairPolicy,
    WorkerRequest,
    WorkerResponseSchema,
    WorkerResponseValidationError,
    auditor_instruction,
    decode_json_response,
)

CHECKLIST_SCOPE_WORKER_ID = "documents.checklist_scope"
#: Mirrors ``context.adapters.CHECKLIST_SCOPE_*_SOURCE_ID``; restated, since a
#: worker may not import the adapter layer.
REGISTER_SOURCE_ID = "register"
REQUIREMENTS_SOURCE_ID = "requirements"
DECISIONS = ("include", "exclude")
MAX_QUESTION_CHARS = 1_500
MAX_EVIDENCE_CHARS = 1_000
MAX_REASON_CHARS = 600


def _sha256_text(value: str) -> str:
    return f"sha256:{hashlib.sha256(value.encode('utf-8')).hexdigest()}"


CHECKLIST_SCOPE_SYSTEM = (
    "[agent:checklist_scope]\n"
    "You are an internal auditor scoping a register of requirements (from "
    "a regulation, a policy or a contract) as a checklist used to review ONE "
    "instance at a time: one outsourcing arrangement, one contract, one case "
    "or file, as the "
    "auditor's instruction names it. Where it names none, the instance is "
    "the one arrangement or transaction the requirements govern.\n\n"
    "Decide every supplied requirement:\n"
    "- `include` when it can be checked against a single instance from that "
    "instance's own records: its contract, its approvals, its risk or "
    "materiality assessment, its due diligence, its monitoring reports and "
    "correspondence. Write `question`: one question the reviewer answers "
    "yes, partly or no for the instance in front of them, answerable from "
    "its file, carrying the actor, timing, threshold and content the "
    "requirement states — \"Does the agreement give the bank and the "
    "regulator a right to audit the service provider?\", not \"Is the "
    "requirement met?\". Write `evidence`: what the reviewer inspects for "
    "this instance to answer it.\n"
    "- `exclude` when it is about the entity as a whole rather than any one "
    "instance: a policy or framework existing or being approved, a function, "
    "committee or reporting line being set up, an entity-wide register, "
    "return or periodic review of the whole programme, a transition date "
    "for existing arrangements. Write `reason`: one sentence saying why it "
    "is not checked per instance.\n\n"
    "A requirement that is entity-wide in form but leaves a mark on each "
    "instance is included and asked about the instance: \"the board approves "
    "material outsourcing\" becomes whether this arrangement was assessed "
    "for materiality and, if material, approved by the board. Never split "
    "one requirement into two entries and never merge two: one decision per "
    "`item_id`.\n\n"
    "`design_coverage`, supplied for a requirement taken from a register a "
    "gap assessment has judged, is the design assessment already recorded "
    "against the entity's policies. It is context; a gap there is "
    "never by itself a reason to include or exclude.\n\n"
    f"{AUDITOR_INSTRUCTION_RULE}\n\n"
    "Return ONE JSON object: `{\"items\": [...]}` with exactly one entry per "
    "supplied requirement, each "
    "`{\"item_id\": \"<as supplied>\", \"decision\": \"include\", "
    "\"question\": \"...\", \"evidence\": \"...\"}` or "
    "`{\"item_id\": \"<as supplied>\", \"decision\": \"exclude\", "
    "\"reason\": \"...\"}`.\n\n"
    f"{JSON_RULES} {LANGUAGE_RULES}"
)


def _contents(request: WorkerRequest, source_id: str) -> list[Mapping[str, Any]]:
    return [
        item.content
        for item in request.context.items
        if item.source_id == source_id and isinstance(item.content, Mapping)
    ]


def _supplied_ids(request: WorkerRequest) -> list[str]:
    return [
        str(item.get("item_id") or "")
        for item in _contents(request, REQUIREMENTS_SOURCE_ID)
        if str(item.get("item_id") or "")
    ]


def _checklist_scope_response_schema(response: object) -> dict[str, Any]:
    raw = decode_json_response(response) if isinstance(response, str) else response
    if not isinstance(raw, Mapping):
        raise WorkerResponseValidationError("The checklist scope response must be a JSON object.")
    entries = raw.get("items")
    if not isinstance(entries, (list, tuple)):
        raise WorkerResponseValidationError("`items` must be an array of decisions.")
    items: list[dict[str, str]] = []
    errors: list[str] = []
    for index, entry in enumerate(entries):
        if not isinstance(entry, Mapping):
            errors.append(f"items[{index}] is not an object")
            continue
        item_id = str(entry.get("item_id") or "").strip()
        decision = str(entry.get("decision") or "").strip().lower()
        if not item_id:
            errors.append(f"items[{index}] has no item_id")
            continue
        if decision not in DECISIONS:
            errors.append(f"items[{index}] ({item_id}): decision must be 'include' or 'exclude'")
            continue
        if decision == "include":
            question = " ".join(str(entry.get("question") or "").split())
            evidence = " ".join(str(entry.get("evidence") or "").split())
            if not question:
                errors.append(f"{item_id}: an included requirement needs its question")
                continue
            if not evidence:
                errors.append(f"{item_id}: an included requirement needs the evidence to inspect")
                continue
            items.append({
                "item_id": item_id,
                "decision": "include",
                "question": question[:MAX_QUESTION_CHARS],
                "evidence": evidence[:MAX_EVIDENCE_CHARS],
            })
        else:
            reason = " ".join(str(entry.get("reason") or "").split())
            if not reason:
                errors.append(f"{item_id}: an excluded requirement needs the reason")
                continue
            items.append({
                "item_id": item_id,
                "decision": "exclude",
                "reason": reason[:MAX_REASON_CHARS],
            })
    if errors:
        raise WorkerResponseValidationError("; ".join(errors[:12]))
    return {"items": items}


def validate_checklist_scope_proposal(
    proposal: Mapping[str, Any], request: WorkerRequest
) -> dict[str, Any]:
    """Exactly one decision for each requirement supplied, and no other."""

    supplied = _supplied_ids(request)
    known = set(supplied)
    seen: dict[str, dict[str, str]] = {}
    unknown: list[str] = []
    repeated: list[str] = []
    for entry in proposal.get("items") or []:
        item_id = str(entry.get("item_id") or "")
        if item_id not in known:
            unknown.append(item_id)
        elif item_id in seen:
            repeated.append(item_id)
        else:
            seen[item_id] = dict(entry)
    missing = [item_id for item_id in supplied if item_id not in seen]
    problems = []
    if unknown:
        problems.append("decisions name requirements not supplied: " + ", ".join(unknown[:10]))
    if repeated:
        problems.append("more than one decision for: " + ", ".join(repeated[:10]))
    if missing:
        problems.append("no decision for: " + ", ".join(missing))
    if problems:
        raise WorkerResponseValidationError(
            "; ".join(problems) + ". Return exactly one decision per supplied item_id."
        )
    return {"items": [seen[item_id] for item_id in supplied]}


def run_checklist_scope_worker(
    request: WorkerRequest,
    gateway: ModelGateway,
    attempt: WorkerAttempt,
) -> str:
    registers = _contents(request, REGISTER_SOURCE_ID)
    requirements = _contents(request, REQUIREMENTS_SOURCE_ID)
    payload: dict[str, Any] = {
        "register": dict(registers[0]) if registers else {},
        "requirements": [dict(item) for item in requirements],
    }
    instruction = auditor_instruction(request)
    if instruction:
        payload["auditor_instruction"] = instruction
    user = (
        "Decide each requirement below for the checklist and return the "
        "JSON object.\n\n" + json.dumps(payload, ensure_ascii=False, indent=2)
    )
    if attempt.is_repair:
        user += (
            "\n\nPREVIOUS RESPONSE WAS REJECTED:\n"
            f"Errors: {json.dumps(list(attempt.validation_errors), ensure_ascii=False)}\n"
            "Return one corrected JSON object with exactly one decision per "
            "supplied item_id."
        )
        if attempt.previous_response:
            user += "\n\nYOUR PREVIOUS RESPONSE:\n" + attempt.previous_response
    return gateway.complete(
        CHECKLIST_SCOPE_SYSTEM,
        user,
        {
            "purpose": "checklist_scope",
            "register_id": str(payload["register"].get("register_id") or ""),
            "requirement_count": len(requirements),
        },
        attempt=attempt.number,
    )


CHECKLIST_SCOPE_RESPONSE_SCHEMA = WorkerResponseSchema(
    schema_id="documents.checklist_scope.response",
    schema_hash=_sha256_text("v1:checklist-scope-include-exclude"),
    validator=_checklist_scope_response_schema,
)
CHECKLIST_SCOPE_WORKER = WorkerDefinition(
    worker_id=CHECKLIST_SCOPE_WORKER_ID,
    prompt_hash=_sha256_text(CHECKLIST_SCOPE_SYSTEM),
    response_schema=CHECKLIST_SCOPE_RESPONSE_SCHEMA,
    repair_policy=WorkerRepairPolicy(
        max_repair_attempts=1,
        guidance_hash=_sha256_text(
            "Repair the checklist scope with one decision per supplied requirement."
        ),
    ),
    implementation=run_checklist_scope_worker,
    semantic_validator=validate_checklist_scope_proposal,
)

WORKERS.register(CHECKLIST_SCOPE_WORKER)


__all__ = [
    "CHECKLIST_SCOPE_SYSTEM",
    "CHECKLIST_SCOPE_WORKER",
    "CHECKLIST_SCOPE_WORKER_ID",
    "run_checklist_scope_worker",
    "validate_checklist_scope_proposal",
]
