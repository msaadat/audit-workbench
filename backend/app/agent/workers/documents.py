"""Registered model workers for the document-analysis workflow.

There are exactly three, and they are the only document map/reduce implementation
in the repository:

``documents.analysis_chunk`` analyzes one bounded source chunk and must ground
every substantive point in an exact excerpt from the chunk it was supplied.
``documents.analysis_reduction`` consolidates the chunk proposals for one
document into a single summary and one set of audit notes, and never sees raw
source.

Both own their prompt, their bundle-to-message transformation, and the part of
the contract the supplied context can decide: response shape, required
human-facing fields, and — for the map worker — citation excerpts that appear
verbatim in the supplied chunk. Neither worker schedules units, reads the
workspace, or persists anything; the map worker's validated proposal is the
reduction's only input.

Citation and text validation reuse ``document_analysis.validate_analysis_map``
and ``validate_analysis_text``: those are the application's own durable analysis
contract rather than engagement content, so they belong to the response contract
these workers enforce.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from pathlib import PurePosixPath
from typing import Any

from ... import cycle_vouching, document_analysis
from .. import workflow
from ..prompts import JSON_RULES, LANGUAGE_RULES
from ..runtime.model_gateway import ModelGateway
from .model import (
    WORKERS,
    WorkerAttempt,
    WorkerContractError,
    WorkerDefinition,
    WorkerRepairPolicy,
    WorkerRequest,
    WorkerResponseSchema,
    WorkerResponseValidationError,
    decode_json_response,
    submission_response,
)

CHUNK_WORKER_ID = "documents.analysis_chunk"
VISUAL_WORKER_ID = "documents.analysis_visual_page"
TRANSCRIBE_WORKER_ID = "documents.page_transcription"
GROUP_MERGE_WORKER_ID = "documents.analysis_group_merge"
REDUCTION_WORKER_ID = "documents.analysis_reduction"


DOCUMENT_METADATA_SOURCE_ID = "document_metadata"
DOCUMENT_OUTLINE_SOURCE_ID = "document_outline"
DOCUMENT_IDENTITY_SOURCE_ID = "document_identity"
DOCUMENT_CHUNK_SOURCE_ID = "document_chunk"
DOCUMENT_VISUAL_SOURCE_ID = "document_page_images"
CHUNK_ANALYSES_SOURCE_ID = "chunk_analyses"

# Some OpenAI-compatible tool-call implementations cap an individual string
# argument at 1,024 characters and flatten embedded newlines. Voucher audit notes
# therefore travel as small structured fragments alongside their structured
# records. Voucher summaries are not model output: the application renders them
# deterministically from the validated, reduced records. Standard document
# narratives do not use a tool call at all.
NARRATIVE_FRAGMENT_MAX_CHARACTERS = 768
NARRATIVE_HEADING_MAX_CHARACTERS = 160
NARRATIVE_MAX_SECTIONS = 16
NARRATIVE_MAX_ITEMS_PER_SECTION = 12
NARRATIVE_MAX_AUDIT_NOTES = 16

# The longest excerpt that still points at something. A citation is an anchor,
# and an excerpt spanning the whole chunk anchors nothing while satisfying every
# containment check trivially. Two lines is enough for a value the source wrapped
# mid-phrase.
CITATION_EXCERPT_CHARACTERS = 240
CITATION_EXCERPT_LINES = 2

STRUCTURED_NARRATIVE_RULES = f"""
Narrative output uses structured fragments so formatting never depends on a
provider preserving newlines inside one long string:
- summary_sections is a non-empty array of sections. Each section has a short
  plain-text heading, paragraphs, and bullets. Put each paragraph or bullet in
  its own array item. Do not include heading markers or newline characters;
  local code renders headings and lists as Markdown.
- audit_notes is an array of concrete observations. Each item has a short
  plain-text title plus observation, why_it_matters, and follow_up. Return an
  empty array only when there is genuinely no specific observation; local code
  then renders the standard no-observations statement.
- Each paragraph, bullet, observation, rationale, and follow-up is limited to
  {NARRATIVE_FRAGMENT_MAX_CHARACTERS} characters. Use another section, paragraph,
  bullet, or note instead of truncating a thought.
"""


CHUNK_SYSTEM = f"""[agent:document_analysis_map]
Produce one durable, typed section note for the supplied source unit as part of
the document itself. Do not turn its content into an audit objective, audit
scope, audit plan, engagement background, risk assessment, or claim that a
control operated.

Infer the document type primarily from source text; metadata is a fallible
classification hint. For policy/procedure/regulation units, use `Purpose` and
`Applicability` framing rather than recasting them as audit `Objective` and
`Scope`.

Return exactly one JSON object with these fields (no tool call):
- `purpose` (required non-empty string): concise 1-3 sentence summary of what
  this section/unit establishes or governs, using `[id]` citation markers.
- `requirements` (array of objects, may be empty): every concrete obligation,
  control, approval, prohibition, or rule stated in this unit. Each object has:
  - `actor` (string): role, committee, department, or party required to act
    (or `"Not stated"` when unspecified);
  - `action` (required non-empty string): concrete obligation, prohibition, or
    control requirement stated clearly enough to serve as a checklist criterion;
  - `timing_or_frequency` (string): when or how often it applies, or `""`;
  - `threshold` (string): monetary, materiality, or numeric trigger/limit, or `""`;
  - `evidence_expected` (string): documented record, approval, report, or
    artifact the text names or implies would show compliance, or `""`;
  - `citation_ids` (non-empty array of citation `id` strings from `citations`).
- `defined_terms` (array of `{{"term", "definition", "citation_ids"}}`).
- `roles` (array of `{{"role", "responsibilities", "citation_ids"}}`).
- `cross_references` (array of `{{"target", "context", "citation_ids"}}`) for
  named policies, SOPs, circulars, regulations, annexures, or clauses.
- `exceptions` (array of `{{"condition", "approval_or_handling", "citation_ids"}}`)
  for exemptions, waivers, overrides, or escalation paths.
- `governance` (object with string keys `issuer`, `owner`, `version`, `status`,
  `approval_date`, `effective_date`, `review_date`, and `citation_ids` array;
  use `""` when not stated). In an opening unit, report important governance
  metadata stated in the text; never infer status or currency from a filename or
  category. Continuation units should omit claims that front-matter metadata is
  missing.
- `notes` (string): freeform Markdown string (using real newline characters)
  for nuance, review observations (missing or unclear governance metadata,
  unresolved placeholders, ambiguous thresholds/timeframes/responsibilities,
  incomplete exception or escalation rules, referenced documents to obtain, or
  operating evidence to verify), and anything the typed fields do not capture.
  Describe omissions as not specified in the supplied document or extract, not
  as proof that the underlying process lacks them. If there is genuinely no
  specific review observation, use: `No specific drafting or control-design
  observations were identified from the supplied text. Operating effectiveness
  was not assessed.`
- `citations` (non-empty array of `{{"id", "page", "excerpt"}}` objects):
  verbatim source excerpts supporting the note.

Keep the note focused and concise (soft target under 12,000 characters
excluding citation excerpts), while preserving every concrete requirement on
dense regulatory or procedural pages rather than dropping obligations.

Every substantive point must reference validated citations. A marker is a
citation's own `id` in square brackets, written exactly as declared in
`citations` (e.g. `c1` is cited as `[c1]`, never `[C1]` or `[1]`), and every
`citation_ids` entry must name a declared `id` in `citations`. Copy each
`excerpt` verbatim from this unit. When a unit spans multiple pages, each page
starts with a `[[page N]]` marker line; set each citation's `page` to the page
where the excerpt appears and never include a `[[page N]]` marker in an excerpt.
Metadata and generated orientation are context only and cannot support
citations. Distinguish documented requirements from evidence that a control
operated, and omit unsupported claims. Keep each excerpt focused on the source
text that supports the point: at most {CITATION_EXCERPT_CHARACTERS} characters
and {CITATION_EXCERPT_LINES} lines. Never join separate source lines with spaces.
An excerpt that is not from this unit is dropped, and every reference naming it
must be repaired: copy the source rather than retype it.
{JSON_RULES} {LANGUAGE_RULES}"""


GROUP_MERGE_SYSTEM = f"""[agent:document_analysis_group_merge]
Consolidate one outline-aligned range of generated chunk analyses into a concise
section digest for downstream document consolidation. You receive no raw source.
When DOCUMENT OUTLINE is supplied, use it to understand where this range sits
within the whole document (including embedded documents and later sections) and
never describe this range as the entire document.
Preserve citation markers, document governance details, process order,
responsibilities, approvals, thresholds, key requirements, and explicit
`not stated` qualifications. Remove repetition within this range and do not
introduce new document facts. Retain concrete audit observations, why they
matter, and follow-up evidence in audit_notes_markdown; it cannot be blank.
Every marker you keep must be an id one of the supplied chunk analyses declares:
never renumber a marker or write a new one, and drop the marker rather than cite
an id no chunk carries. Return exactly summary_markdown and audit_notes_markdown.
{JSON_RULES} {LANGUAGE_RULES}"""


REDUCTION_SYSTEM = f"""[agent:document_analysis_reduce]
Consolidate generated chunk analyses into one document-centric summary, one
concise abstract for downstream planning context, and one set of useful audit
notes. You receive no raw source. When DOCUMENT OUTLINE is supplied, use its
headings, page count, and embedded-document ranges to reflect the document's
full structure accurately (for example, distinguishing front-matter change
summaries from the body of a policy) without inventing content for sections not
present in the supplied analyses. Preserve citation markers, document type,
governance metadata, process order, responsibilities, approvals, key
requirements, and explicit `not stated` qualifications. Remove duplication and
do not introduce new document facts. Do not convert the result into audit
objective/scope, engagement background, an audit plan, or a control-operation
claim. Write abstract_markdown as a concise ~1,500-2,000 character overview of
the document's identity, scope, governance, and core obligations so multiple
documents fit within downstream planning budgets. Audit notes must retain
concrete observations, why they matter, and follow-up evidence; they cannot be
blank. Every marker you keep must be an id one of the supplied chunk analyses
declares: never renumber a marker or write a new one, and drop the marker
rather than cite an id no chunk carries. Return exactly abstract_markdown,
summary_markdown, and audit_notes_markdown.
{JSON_RULES} {LANGUAGE_RULES}"""


TRANSCRIBE_SYSTEM = f"""[agent:document_page_transcription]
Transcribe all visible text, headings, lists, tables, stamps, signatures,
dates, labels, and annotations from the supplied page image into faithful
Markdown in reading order. The views may contain an overview followed by
overlapping detail tiles; treat them as one page and do not duplicate text
visible in more than one part.

Transcribe verbatim — do not summarize, paraphrase, comment, or omit sections.
Preserve Markdown headings, tables, numbers, and names exactly as printed or
written. If a word or signature is unreadable, write `[illegible]` in place of
only that unreadable span rather than guessing or refusing the page.

Return one JSON object with `transcription_markdown` (string) and optional `blank_page` (boolean).
If the page carries no text or marks at all, return {{"transcription_markdown": "", "blank_page": true}}.
{JSON_RULES}"""


VISUAL_SYSTEM = f"""[agent:document_analysis_visual_map]
Analyze the supplied normalized views as one page or standalone image. The
views may contain one overview followed by overlapping detail tiles; treat them
as parts of the same source and do not duplicate content visible in more than
one part.

Return exactly transcription_markdown, summary_markdown,
audit_notes_markdown, and citations. Transcribe meaningful labels, hierarchy,
relationships, table cells, annotations, and other visually encoded content in
reading order. The summary must remain document-centric and neutral. Audit notes
must distinguish a generated visual interpretation from evidence that a control
operated.

Each citation must use kind `visual`, the supplied page, an optional normalized
region with x, y, width, and height between 0 and 1, a short description, and
the tile_order that shows it. A visual description is not a verbatim quote.
Cite at least one material visual fact. {JSON_RULES} {LANGUAGE_RULES}"""


def _sha256_text(value: str) -> str:
    return f"sha256:{hashlib.sha256(value.encode('utf-8')).hexdigest()}"


def _plain_json(value: object) -> object:
    if isinstance(value, Mapping):
        return {str(key): _plain_json(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain_json(item) for item in value]
    return value


def _source_items(request: WorkerRequest, source_id: str) -> list[object]:
    return [
        item.content for item in request.context.items if item.source_id == source_id
    ]


def _resolved_item(request: WorkerRequest, source_id: str) -> Mapping[str, Any]:
    matches = _source_items(request, source_id)
    if len(matches) != 1:
        raise WorkerContractError(
            f"Context source '{source_id}' must supply exactly one item."
        )
    value = _plain_json(matches[0])
    if not isinstance(value, Mapping):
        raise WorkerContractError(f"Context source '{source_id}' must supply an object.")
    return value


def document_metadata(document: Mapping[str, Any]) -> dict:
    """Return useful classification context without internal storage paths."""

    relative_path = str(document.get("relative_path") or "").replace("\\", "/")
    folder = str(PurePosixPath(relative_path).parent) if relative_path else ""
    if folder == ".":
        folder = ""
    values = {
        "document_id": document.get("id"),
        "title": document.get("title"),
        "original_filename": document.get("source"),
        "category": document.get("category"),
        "folder_context": folder,
        "user_note": document.get("note"),
    }
    return {key: value for key, value in values.items() if value not in (None, "")}


def _json_object(response: str) -> dict[str, Any]:
    """Parse the shared fenced-or-bare JSON envelope, saying where it broke.

    This used to carry its own copy of the decoder and report only "the response
    is not a valid JSON object" — true, and unactionable: it locates nothing, so
    a response with one unescaped quote in two thousand characters is re-emitted
    with the same quote in the same place until the repair allowance runs out.
    A live map response spent its single repair turn on exactly that, over a
    stray quote in `only the "Agreed" decision`.
    """

    payload = decode_json_response(response)
    if not isinstance(payload, dict):
        raise WorkerResponseValidationError("the response must be a JSON object")
    return payload


def _narrative_submission_properties() -> dict[str, Any]:
    """Return the provider-safe narrative shape the text workers share.

    No individual generated string may reach the provider's observed 1,024
    character boundary.  Arrays remove that boundary from the complete
    narrative, and the closed objects keep Markdown layout deterministic.
    """

    fragment = {
        "type": "string",
        "minLength": 1,
        "maxLength": NARRATIVE_FRAGMENT_MAX_CHARACTERS,
    }
    return {
        "summary_sections": {
            "type": "array",
            "minItems": 1,
            "maxItems": NARRATIVE_MAX_SECTIONS,
            "items": {
                "type": "object",
                "properties": {
                    "heading": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": NARRATIVE_HEADING_MAX_CHARACTERS,
                    },
                    "paragraphs": {
                        "type": "array",
                        "maxItems": NARRATIVE_MAX_ITEMS_PER_SECTION,
                        "items": dict(fragment),
                    },
                    "bullets": {
                        "type": "array",
                        "maxItems": NARRATIVE_MAX_ITEMS_PER_SECTION,
                        "items": dict(fragment),
                    },
                },
                "required": ["heading", "paragraphs", "bullets"],
                "additionalProperties": False,
            },
        },
        "audit_notes": {
            "type": "array",
            "maxItems": NARRATIVE_MAX_AUDIT_NOTES,
            "items": {
                "type": "object",
                "properties": {
                    "title": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": NARRATIVE_HEADING_MAX_CHARACTERS,
                    },
                    "observation": dict(fragment),
                    "why_it_matters": dict(fragment),
                    "follow_up": dict(fragment),
                },
                "required": [
                    "title",
                    "observation",
                    "why_it_matters",
                    "follow_up",
                ],
                "additionalProperties": False,
            },
        },
    }


def _narrative_fragment(value: object, label: str, *, heading: bool = False) -> str:
    if not isinstance(value, str):
        raise WorkerResponseValidationError(f"`{label}` must be a string")
    text = value.strip()
    if not text:
        raise WorkerResponseValidationError(f"`{label}` cannot be blank")
    if "\n" in text or "\r" in text:
        raise WorkerResponseValidationError(
            f"`{label}` must be one fragment without newline characters"
        )
    limit = (
        NARRATIVE_HEADING_MAX_CHARACTERS
        if heading
        else NARRATIVE_FRAGMENT_MAX_CHARACTERS
    )
    if len(text) > limit:
        raise WorkerResponseValidationError(
            f"`{label}` exceeds {limit} characters; split it into more fragments"
        )
    if heading and text.startswith("#"):
        raise WorkerResponseValidationError(
            f"`{label}` must be plain text without Markdown heading markers"
        )
    return text


def _narrative_array(value: object, label: str) -> list[str]:
    if not isinstance(value, list):
        raise WorkerResponseValidationError(f"`{label}` must be an array")
    if len(value) > NARRATIVE_MAX_ITEMS_PER_SECTION:
        raise WorkerResponseValidationError(
            f"`{label}` has more than {NARRATIVE_MAX_ITEMS_PER_SECTION} items"
        )
    return [
        _narrative_fragment(item, f"{label}[{index}]")
        for index, item in enumerate(value)
    ]


#: A citation marker: a bracketed id that is not one half of a Markdown link.
#: The narrative is Markdown, so `[Portal](https://…)` and `[label][ref]` are
#: prose. Reading either as a marker would reject a legitimate link — and, now
#: that an unbound marker is stripped rather than merely reported, mangle it.
_CITATION_MARKER_RE = re.compile(
    r"(?<!\])\[([A-Za-z][A-Za-z0-9_-]{0,63})\](?![(\[])"
)

#: How many supplied markers a repair message names before it summarizes. Long
#: enough to list a typical chunk's citations in full, short enough that the
#: guidance does not crowd out the other errors sharing the turn.
_MARKER_GUIDANCE_LIMIT = 24


def _citation_marker_ids(text: str) -> set[str]:
    return set(_CITATION_MARKER_RE.findall(text))


def _replace_citation_markers(text: str, aliases: Mapping[str, str]) -> str:
    return _CITATION_MARKER_RE.sub(
        lambda match: f"[{aliases.get(match.group(1), match.group(1))}]",
        text,
    )


def _supplied_citation_ids(payload: Mapping[str, Any]) -> list[str]:
    """The citation ids a response declared, in the order it declared them.

    Order is the response's own, not sorted: ``c2`` before ``c10`` reads as the
    numbering the model chose, where a lexical sort would read as a jumble.
    """

    ordered: list[str] = []
    seen: set[str] = set()
    for item in payload.get("citations") or []:
        if not isinstance(item, Mapping):
            continue
        value = str(item.get("id") or "")
        if value and value not in seen:
            seen.add(value)
            ordered.append(value)
    return ordered


def _citation_case_map(supplied_ids: Iterable[str]) -> dict[str, str]:
    """Fold every case variant of a supplied id onto the id itself.

    A marker's case carries no information: ``[C8]`` and ``[c8]`` name the same
    citation, and the recognizer above accepts either. Rejecting the difference
    spends a repair turn on a correction with exactly one possible outcome —
    and a run whose repair allowance is spent that way fails holding an answer
    that was already right. Normalize the drift instead; reserve rejection for
    markers that name no supplied citation at all.
    """

    canonical: dict[str, str] = {}
    for value in supplied_ids:
        if value:
            canonical.setdefault(value.casefold(), value)
    return canonical


def _normalize_citation_markers(text: str, canonical: Mapping[str, str]) -> str:
    return _CITATION_MARKER_RE.sub(
        lambda match: f"[{canonical.get(match.group(1).casefold(), match.group(1))}]",
        text,
    )


#: One marker, the single space either side of it, and the punctuation it sat
#: in front of — everything removing a marker has to reason about to leave
#: prose behind rather than a gap and a stray comma.
_MARKER_SPAN_RE = re.compile(
    r"(?P<before>[ \t]?)(?<!\])\[(?P<id>[A-Za-z][A-Za-z0-9_-]{0,63})\](?![(\[])"
    r"(?P<after>[ \t]?)(?P<punctuation>[.,;:!?]?)"
)
#: Whitespace a removed marker stranded in front of the punctuation it sat
#: before, or in front of the marker that followed it.
_STRANDED_SPACE_RE = re.compile(r"[ \t]+([.,;:!?)])")


def _strip_unbound_markers(text: str, bound: Collection[str]) -> str:
    """Remove every marker naming no citation in ``bound``, and only those."""

    def replace(match: re.Match[str]) -> str:
        if match.group("id") in bound:
            return match.group(0)
        # Spaced on both sides, the marker sat between two words that still
        # need separating. Otherwise it opened or closed its phrase and takes
        # its own spacing with it.
        separator = match.group("after") if match.group("before") else ""
        punctuation = match.group("punctuation")
        preceding = match.string[: match.start()].rstrip()
        if punctuation and preceding.endswith(punctuation):
            # `Ltd. [c4].` — the marker was parked between a sentence that had
            # already ended and the full stop written for it. Keeping both
            # leaves `Ltd..`, which reads as a typo the source never made.
            punctuation = ""
        return separator + punctuation

    stripped = _MARKER_SPAN_RE.sub(replace, text)
    return "\n".join(
        _STRANDED_SPACE_RE.sub(r"\1", line) for line in stripped.split("\n")
    )


def _marker_guidance(supplied_ids: Sequence[str]) -> str:
    """Name the markers a repair turn may actually use.

    "must cite a supplied citation marker" restates the rule the response just
    broke without naming a single value that would satisfy it, leaving the model
    to guess at the spelling of ids it cannot see quoted anywhere. Listing them
    turns the guess into a lookup.
    """

    if not supplied_ids:
        return (
            "no citations were supplied, so add the citation itself before "
            "citing it"
        )
    shown = list(supplied_ids[:_MARKER_GUIDANCE_LIMIT])
    listed = ", ".join(f"[{value}]" for value in shown)
    if len(supplied_ids) > len(shown):
        listed += f", … ({len(supplied_ids)} citations supplied in total)"
    return f"the markers this response supplies are {listed}"


def _structured_narrative(payload: Mapping[str, Any]) -> tuple[str, str, str]:
    """Assemble provider-safe fragments into stable application Markdown.

    Freeform markdown fields remain readable for the standard document worker
    and for proposal sidecars written before the structured shape existed.
    """

    structured = "summary_sections" in payload or "audit_notes" in payload
    if not structured:
        return (
            str(payload.get("summary_markdown") or ""),
            str(payload.get("audit_notes_markdown") or ""),
            "legacy_markdown",
        )

    sections = payload.get("summary_sections")
    notes = payload.get("audit_notes")
    if not isinstance(sections, list) or not sections:
        raise WorkerResponseValidationError(
            "`summary_sections` must be a non-empty array"
        )
    if len(sections) > NARRATIVE_MAX_SECTIONS:
        raise WorkerResponseValidationError(
            f"`summary_sections` has more than {NARRATIVE_MAX_SECTIONS} items"
        )
    if not isinstance(notes, list):
        raise WorkerResponseValidationError("`audit_notes` must be an array")
    if len(notes) > NARRATIVE_MAX_AUDIT_NOTES:
        raise WorkerResponseValidationError(
            f"`audit_notes` has more than {NARRATIVE_MAX_AUDIT_NOTES} items"
        )

    summary_parts: list[str] = []
    cited_text: list[str] = []
    for index, raw in enumerate(sections):
        if not isinstance(raw, Mapping):
            raise WorkerResponseValidationError(
                f"`summary_sections[{index}]` must be an object"
            )
        heading = _narrative_fragment(
            raw.get("heading"), f"summary_sections[{index}].heading", heading=True
        )
        paragraphs = _narrative_array(
            raw.get("paragraphs"), f"summary_sections[{index}].paragraphs"
        )
        bullets = _narrative_array(
            raw.get("bullets"), f"summary_sections[{index}].bullets"
        )
        if not paragraphs and not bullets:
            raise WorkerResponseValidationError(
                f"`summary_sections[{index}]` needs a paragraph or bullet"
            )
        blocks = [f"## {heading}"]
        if paragraphs:
            blocks.append("\n\n".join(paragraphs))
            cited_text.extend(paragraphs)
        if bullets:
            blocks.append("\n".join(f"- {item}" for item in bullets))
            cited_text.extend(bullets)
        summary_parts.append("\n\n".join(blocks))

    note_parts = ["## Audit notes"]
    for index, raw in enumerate(notes):
        if not isinstance(raw, Mapping):
            raise WorkerResponseValidationError(
                f"`audit_notes[{index}]` must be an object"
            )
        title = _narrative_fragment(
            raw.get("title"), f"audit_notes[{index}].title", heading=True
        )
        observation = _narrative_fragment(
            raw.get("observation"), f"audit_notes[{index}].observation"
        )
        why = _narrative_fragment(
            raw.get("why_it_matters"), f"audit_notes[{index}].why_it_matters"
        )
        follow_up = _narrative_fragment(
            raw.get("follow_up"), f"audit_notes[{index}].follow_up"
        )
        cited_text.extend((observation, why, follow_up))
        note_parts.append(
            f"### {index + 1}. {title}\n\n{observation}\n\n"
            f"**Why it matters:** {why}\n\n**Follow-up:** {follow_up}"
        )
    if not notes:
        note_parts.append(
            "No specific drafting or control-design observations were identified "
            "from the supplied text. Operating effectiveness was not assessed."
        )

    supplied_ids = _supplied_citation_ids(payload)
    canonical = _citation_case_map(supplied_ids)
    guidance = _marker_guidance(supplied_ids)
    # Case is folded on the assembled Markdown as well as on the cited
    # fragments, so what is rendered, what is validated here, and what the
    # surviving-citation check reads later all carry the same canonical ids.
    summary = _normalize_citation_markers("\n\n".join(summary_parts), canonical)
    audit_notes = _normalize_citation_markers("\n\n".join(note_parts), canonical)
    marker_ids = _citation_marker_ids(
        _normalize_citation_markers("\n".join(cited_text), canonical)
    )
    errors: list[str] = []
    if not _citation_marker_ids(summary):
        errors.append(
            "`summary_sections` must cite at least one supplied citation "
            f"marker — {guidance}"
        )
    unknown = sorted(marker_ids - set(supplied_ids))
    if unknown:
        errors.append(
            "narrative citation marker(s) have no supplied citation: "
            + ", ".join(f"[{value}]" for value in unknown)
            + f" — {guidance}"
        )
    if errors:
        raise WorkerResponseValidationError(errors)
    return summary, audit_notes, "structured_blocks_v1"


def _narrative_bound_to_citations(
    result: Mapping[str, Any],
    *,
    declared_ids: Sequence[str] = (),
) -> Mapping[str, Any]:
    """Return ``result`` with every narrative marker naming a citation it carries.

    A marker is a promise that the sentence rests on an anchor a reader — and
    ``executors.planning._resolved_criteria_refs`` — can open. Two things break
    that promise: an id the response never declared, and one whose excerpt
    ``document_analysis.validate_citations`` dropped for not appearing verbatim
    in the supplied source. Either leaves prose citing a record no consumer can
    find, and the RCM consumer skips an id it cannot resolve without a word, so
    an unbound marker stays invisible until criteria go missing at commit.

    The check this replaces ran only for the structured narrative shape,
    which the standard document workers never emit — their prompt asks for
    freeform Markdown and calls no tool — so nothing ever checked the analyses
    that actually carry these markers. This runs on every narrative, whatever
    shape it arrived in.

    Rejecting spends the repair turn where it can help: the model re-copies the
    excerpt and the citation survives. When the allowance is spent, the
    stripped narrative is the partial — the statement stays and only the anchor
    it could not honour goes, which is what the analysis already was, minus the
    promise it could not keep.
    """

    bound = _supplied_citation_ids({"citations": result.get("citations") or []})
    canonical = _citation_case_map(bound)
    abstract = _normalize_citation_markers(
        str(result.get("abstract_markdown") or ""), canonical
    )
    summary = _normalize_citation_markers(
        str(result.get("summary_markdown") or ""), canonical
    )
    audit_notes = _normalize_citation_markers(
        str(result.get("audit_notes_markdown") or ""), canonical
    )
    normalized = {
        **result,
        "summary_markdown": summary,
        "audit_notes_markdown": audit_notes,
        **({"abstract_markdown": abstract} if abstract else {}),
    }
    unbound = sorted(
        (
            _citation_marker_ids(abstract)
            | _citation_marker_ids(summary)
            | _citation_marker_ids(audit_notes)
        )
        - set(bound)
    )
    if not unbound:
        return normalized

    declared = set(declared_ids)
    guidance = _marker_guidance(bound)
    errors: list[str] = []
    dropped = [value for value in unbound if value in declared]
    if dropped:
        errors.append(
            "narrative citation marker(s) did not survive exact source "
            "validation: "
            + ", ".join(f"[{value}]" for value in dropped)
            + f" — {guidance}"
        )
    invented = [value for value in unbound if value not in declared]
    if invented:
        errors.append(
            "narrative citation marker(s) have no supplied citation: "
            + ", ".join(f"[{value}]" for value in invented)
            + f" — {guidance}"
        )
    raise WorkerResponseValidationError(
        errors,
        partial={
            **normalized,
            **(
                {"abstract_markdown": _strip_unbound_markers(abstract, set(bound))}
                if abstract
                else {}
            ),
            "summary_markdown": _strip_unbound_markers(summary, set(bound)),
            "audit_notes_markdown": _strip_unbound_markers(audit_notes, set(bound)),
        },
    )


def _citation_submission_tool(
    name: str,
    *,
    description: str,
) -> dict[str, Any]:
    """Return the provider-enforced shape shared by text document workers."""

    properties: dict[str, Any] = {
        **_narrative_submission_properties(),
        "citations": {
            "type": "array",
            "minItems": 1,
            "items": {
                "type": "object",
                "properties": {
                    # Constrained to the shape the narrative markers use, so the
                    # provider settles the spelling rather than the validator
                    # rejecting a response over it. An id is cited by writing it
                    # in square brackets exactly as declared: id "c1" is [c1].
                    "id": {
                        "type": "string",
                        "minLength": 1,
                        "pattern": "^c[0-9]{1,3}$",
                        "description": (
                            "Lower-case 'c' followed by the citation's number, "
                            "e.g. c1. Cite it in the narrative as [c1]."
                        ),
                    },
                    "page": {"type": "integer", "minimum": 1},
                    "excerpt": {"type": "string", "minLength": 1},
                },
                "required": ["id", "page", "excerpt"],
                "additionalProperties": False,
            },
        },
    }
    required = ["summary_sections", "audit_notes", "citations"]
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required,
                "additionalProperties": False,
            },
        },
    }


def _repair_note(attempt: WorkerAttempt, instruction: str) -> str:
    """The prose half of a repair: what was wrong, then what to do about it."""

    return (
        "Your previous response could not be used:\n- "
        + "\n- ".join(attempt.validation_errors)
        + "\n\n"
        + instruction
    )


def _repair_conversation(
    user: str,
    *,
    tool: str,
    attempt: WorkerAttempt,
    instruction: str,
) -> list[dict[str, Any]] | None:
    """Replay a rejected submission as the tool result it actually was.

    A repair used to be a fresh single-turn request with the rejected arguments
    pasted into the user message as quoted text. Every provider call runs at
    temperature 0 on a first attempt, so that request re-derived the tokens it
    was meant to correct: two repairs in the procurement run returned
    arguments byte-identical to the response being repaired, and the document
    failed having spent three calls on one answer.

    Handing the model back its own tool call, and the validator's verdict as a
    ``tool`` message, puts the rejection where a tool-trained model already
    looks for it. The trailing user turn restates the same faults in prose
    rather than relying on the tool message alone — the duplication costs a few
    tokens and buys the same guidance on providers that weight the last user
    turn far more heavily than a tool result.

    Returns ``None`` when there is no prior submission to replay — a worker
    attempt may legitimately carry guidance without one — and the caller falls
    back to the single-turn text form.
    """

    if not attempt.is_repair or not attempt.previous_response:
        return None
    try:
        arguments = json.loads(attempt.previous_response)
    except json.JSONDecodeError:
        return None
    # The sentinel means the model never called the tool. There is no submission
    # to hand back, and inventing one would teach it the wrong shape.
    if not isinstance(arguments, dict) or arguments.get("_submission_error"):
        return None
    call_id = f"repair_{attempt.number - 1}_{tool}"
    return [
        {"role": "user", "content": user},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": call_id,
                    "type": "function",
                    "function": {
                        "name": tool,
                        "arguments": attempt.previous_response,
                    },
                }
            ],
        },
        {
            "role": "tool",
            "tool_call_id": call_id,
            "name": tool,
            "content": json.dumps(
                {"accepted": False, "errors": list(attempt.validation_errors)},
                ensure_ascii=False,
            ),
        },
        {"role": "user", "content": _repair_note(attempt, instruction)},
    ]


# --------------------------------------------------------------------------- #
# documents.analysis_chunk (P9.4)
# --------------------------------------------------------------------------- #
_TYPED_SECTION_NOTE_KEYS = frozenset(
    {
        "purpose",
        "requirements",
        "defined_terms",
        "roles",
        "cross_references",
        "exceptions",
        "governance",
        "notes",
    }
)
_GOVERNANCE_STRING_FIELDS = (
    "issuer",
    "owner",
    "version",
    "status",
    "approval_date",
    "effective_date",
    "review_date",
)
_PRIOR_CHUNK_PREFIX_RE = re.compile(r"^(?:ac\d+|v\d+)-(.+)$", re.IGNORECASE)


def _normalize_citation_ids(raw: Mapping[str, Any]) -> list[str]:
    values: list[str] = []
    raw_list = raw.get("citation_ids")
    if isinstance(raw_list, (list, tuple)):
        for item in raw_list:
            text = str(item or "").strip()
            if text and text not in values:
                values.append(text)
    elif isinstance(raw_list, str) and raw_list.strip():
        values.append(raw_list.strip())
    for alias in ("citation_id", "citation"):
        single = str(raw.get(alias) or "").strip()
        if single and single not in values:
            values.append(single)
    return values


def _normalize_typed_list(
    raw: object,
    field_name: str,
    *,
    required_key: str,
    string_keys: tuple[str, ...],
) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise WorkerResponseValidationError(f"`{field_name}` must be an array of objects")
    items: list[dict[str, Any]] = []
    for index, entry in enumerate(raw, start=1):
        if not isinstance(entry, dict):
            raise WorkerResponseValidationError(
                f"`{field_name}[{index}]` must be an object"
            )
        normalized: dict[str, Any] = {
            key: str(entry.get(key) or "").strip() for key in string_keys
        }
        if not normalized.get(required_key):
            raise WorkerResponseValidationError(
                f"`{field_name}[{index}].{required_key}` cannot be blank"
            )
        cids = _normalize_citation_ids(entry)
        normalized["citation_ids"] = cids
        normalized["citation_id"] = cids[0] if cids else ""
        items.append(normalized)
    return items


def _normalize_governance(raw: object) -> dict[str, Any]:
    if raw is None:
        return {**{key: "" for key in _GOVERNANCE_STRING_FIELDS}, "citation_ids": []}
    if not isinstance(raw, dict):
        raise WorkerResponseValidationError("`governance` must be an object")
    gov: dict[str, Any] = {
        key: str(raw.get(key) or "").strip() for key in _GOVERNANCE_STRING_FIELDS
    }
    gov["citation_ids"] = _normalize_citation_ids(raw)
    return gov


def _is_typed_section_note_payload(payload: Mapping[str, Any]) -> bool:
    if "summary_markdown" in payload or "audit_notes_markdown" in payload:
        return False
    return bool(_TYPED_SECTION_NOTE_KEYS & set(payload.keys()))


def _chunk_response_schema(response: str) -> Mapping[str, Any]:
    payload = _json_object(response)
    if payload.get("_submission_error"):
        raise WorkerResponseValidationError(str(payload["_submission_error"]))
    citations = payload.get("citations")
    if citations is None:
        citations = []
    if not isinstance(citations, list) or any(
        not isinstance(item, dict) for item in citations
    ):
        raise WorkerResponseValidationError("`citations` must be an array of objects")

    if _is_typed_section_note_payload(payload):
        purpose = str(payload.get("purpose") or "").strip()
        if not purpose:
            raise WorkerResponseValidationError("`purpose` is required and cannot be blank")
        requirements = _normalize_typed_list(
            payload.get("requirements"),
            "requirements",
            required_key="action",
            string_keys=(
                "actor",
                "action",
                "timing_or_frequency",
                "threshold",
                "evidence_expected",
            ),
        )
        defined_terms = _normalize_typed_list(
            payload.get("defined_terms"),
            "defined_terms",
            required_key="term",
            string_keys=("term", "definition"),
        )
        roles = _normalize_typed_list(
            payload.get("roles"),
            "roles",
            required_key="role",
            string_keys=("role", "responsibilities"),
        )
        cross_references = _normalize_typed_list(
            payload.get("cross_references"),
            "cross_references",
            required_key="target",
            string_keys=("target", "context"),
        )
        exceptions = _normalize_typed_list(
            payload.get("exceptions"),
            "exceptions",
            required_key="condition",
            string_keys=("condition", "approval_or_handling"),
        )
        governance = _normalize_governance(payload.get("governance"))
        notes = str(payload.get("notes") or "").strip()
        return {
            "note_format": "typed",
            "purpose": purpose,
            "requirements": requirements,
            "defined_terms": defined_terms,
            "roles": roles,
            "cross_references": cross_references,
            "exceptions": exceptions,
            "governance": governance,
            "notes": notes,
            "citations": citations,
        }

    summary, audit_notes, narrative_contract = _structured_narrative(payload)
    return {
        "note_format": "legacy_narrative",
        "summary_markdown": summary,
        "audit_notes_markdown": audit_notes,
        "citations": citations,
        "_narrative_contract": narrative_contract,
    }


def _supplied_chunk(request: WorkerRequest) -> Mapping[str, Any]:
    chunk = _resolved_item(request, DOCUMENT_CHUNK_SOURCE_ID)
    if not str(chunk.get("text") or ""):
        raise WorkerContractError("The supplied document chunk carries no text.")
    return chunk


def _chunk_citation_prefix(chunk_id: str, *, visual: bool = False, page: int = 0) -> str:
    """Return a short, deterministic, globally unique citation prefix for one unit."""
    if visual:
        return f"v{max(0, int(page)):03d}"
    match = re.match(r"^AC-0*(\d+)$", str(chunk_id or "").strip(), re.IGNORECASE)
    if match:
        return f"ac{int(match.group(1)):02d}"
    slug = re.sub(r"[^a-z0-9]+", "", str(chunk_id or "").lower())
    if not slug:
        return "ac00"
    if not slug[0].isalpha():
        return f"c{slug}"
    return slug


def _rewrite_citation_id_list(
    raw_ids: Sequence[Any] | None, aliases: Mapping[str, str]
) -> list[str]:
    rewritten: list[str] = []
    for raw in raw_ids or ():
        cid = str(raw or "").strip()
        if not cid:
            continue
        mapped = aliases.get(cid, cid)
        if mapped not in rewritten:
            rewritten.append(mapped)
    return rewritten


def planning_points(reading):
    yield reading["executive_summary"]
    for key in ("developments", "outlook", "risk_drivers", "uncertainties"):
        yield from reading[key]


def remap_planning_citations(reading, aliases):
    updated = _plain_json(reading)
    for point in planning_points(updated):
        point["citation_ids"] = [aliases.get(cid, cid) for cid in point["citation_ids"]]
    return updated


def _prefix_chunk_citations(result: Mapping[str, Any], prefix: str) -> dict[str, Any]:
    """Prefix citation ids and rewrite matching markers and typed references deterministically."""
    aliases: dict[str, str] = {}
    rewritten: list[dict[str, Any]] = []
    used: set[str] = set()
    prefix_token = f"{prefix}-"
    for index, raw in enumerate(result.get("citations") or [], start=1):
        if not isinstance(raw, Mapping):
            continue
        item = dict(raw)
        old_id = str(item.get("id") or f"c{index}")
        if old_id.lower().startswith(prefix_token.lower()):
            new_id = old_id
        else:
            prior = _PRIOR_CHUNK_PREFIX_RE.match(old_id)
            raw_local = prior.group(1) if prior else old_id
            local = re.sub(r"[^a-z0-9_]+", "", raw_local.lower())
            if not local or not local[0].isalpha():
                local = f"c{local or index}"
            new_id = f"{prefix_token}{local}"
        if new_id in used:
            suffix = index
            candidate = f"{prefix_token}c{suffix}"
            while candidate in used:
                suffix += 1
                candidate = f"{prefix_token}c{suffix}"
            new_id = candidate
        used.add(new_id)
        aliases[old_id] = new_id
        item["id"] = new_id
        rewritten.append(item)
    summary = _replace_citation_markers(
        str(result.get("summary_markdown") or ""), aliases
    )
    audit_notes = _replace_citation_markers(
        str(result.get("audit_notes_markdown") or ""), aliases
    )
    updated: dict[str, Any] = {
        **result,
        "summary_markdown": summary,
        "audit_notes_markdown": audit_notes,
        "citations": rewritten,
    }
    if "planning_reading" in updated:
        updated["planning_reading"] = remap_planning_citations(updated["planning_reading"], aliases)
        updated["abstract_markdown"] = _replace_citation_markers(
            str(updated.get("abstract_markdown") or ""), aliases
        )
    if "purpose" in updated:
        updated["purpose"] = _replace_citation_markers(
            str(updated.get("purpose") or ""), aliases
        )
    if "notes" in updated:
        updated["notes"] = _replace_citation_markers(
            str(updated.get("notes") or ""), aliases
        )
    for list_key in (
        "requirements",
        "defined_terms",
        "roles",
        "cross_references",
        "exceptions",
    ):
        if isinstance(updated.get(list_key), list):
            new_items: list[dict[str, Any]] = []
            for entry in updated[list_key]:
                if not isinstance(entry, Mapping):
                    continue
                copy_entry = dict(entry)
                cids = _rewrite_citation_id_list(
                    copy_entry.get("citation_ids")
                    or ([copy_entry["citation_id"]] if copy_entry.get("citation_id") else []),
                    aliases,
                )
                copy_entry["citation_ids"] = cids
                copy_entry["citation_id"] = cids[0] if cids else ""
                new_items.append(copy_entry)
            updated[list_key] = new_items
    if isinstance(updated.get("governance"), Mapping):
        gov = dict(updated["governance"])
        gov["citation_ids"] = _rewrite_citation_id_list(
            gov.get("citation_ids"), aliases
        )
        updated["governance"] = gov
    return updated


def reprefix_section_note(
    note: Mapping[str, Any], chunk_id: str
) -> dict[str, Any]:
    """Re-prefix a reused durable section note to match its current ordinal ``chunk_id``."""
    updated = _prefix_chunk_citations(note, _chunk_citation_prefix(chunk_id))
    updated["chunk_id"] = str(chunk_id)
    return updated


def _bind_and_prefix_citations(
    result: Mapping[str, Any],
    prefix: str,
    *,
    declared_ids: Sequence[str] = (),
) -> Mapping[str, Any]:
    try:
        bound = _narrative_bound_to_citations(result, declared_ids=declared_ids)
    except WorkerResponseValidationError as error:
        if error.partial is not None:
            raise WorkerResponseValidationError(
                error.errors,
                partial=_prefix_chunk_citations(error.partial, prefix),
            ) from error
        raise
    return _prefix_chunk_citations(bound, prefix)


def _first_purpose_from_markdown(summary_markdown: str) -> str:
    for raw_line in str(summary_markdown or "").splitlines():
        line = raw_line.strip()
        if line and not line.startswith("#"):
            return line
    return str(summary_markdown or "").strip()


def _validate_typed_section_note_proposal(
    proposal: Mapping[str, Any],
    chunk: Mapping[str, Any],
    document: Mapping[str, Any],
    source_sha1: str,
) -> Mapping[str, Any]:
    """Validate a typed section note against its supplied unit and verbatim excerpts."""
    citations = document_analysis.validate_citations(
        list(proposal.get("citations") or []), [dict(chunk)], source_sha1
    )
    if not citations:
        raise WorkerResponseValidationError(
            "citations contained no exact excerpt from the supplied source chunk"
        )
    purpose = str(proposal.get("purpose") or "").strip()
    if not purpose:
        raise WorkerResponseValidationError("`purpose` cannot be blank")
    notes = str(proposal.get("notes") or "").strip()
    for label, text_value in (("purpose", purpose), ("notes", notes)):
        if text_value:
            ratio = document_analysis.non_latin_letter_ratio(text_value)
            if ratio > document_analysis.NARRATIVE_NON_LATIN_LIMIT:
                raise WorkerResponseValidationError(
                    f"{label} is not written in English: {round(ratio * 100)}% of its "
                    "letters are outside the Latin script. Write the section note in "
                    "English and keep quoted source text in citation excerpts."
                )

    kept_ids = {str(item["id"]) for item in citations}
    declared_ids = set(_supplied_citation_ids(proposal))
    errors: list[str] = []

    def _check_id_list(cids: Sequence[str], context_label: str, *, required: bool) -> list[str]:
        valid: list[str] = []
        dropped: list[str] = []
        unknown: list[str] = []
        for cid in cids:
            if cid in kept_ids:
                if cid not in valid:
                    valid.append(cid)
            elif cid in declared_ids:
                dropped.append(cid)
            else:
                unknown.append(cid)
        if dropped:
            errors.append(
                f"{context_label} referenced dropped citation(s) {', '.join(dropped)} "
                "whose excerpt did not match the supplied source unit"
            )
        if unknown:
            errors.append(
                f"{context_label} referenced undeclared citation id(s) {', '.join(unknown)}"
            )
        if required and not valid and not dropped and not unknown:
            errors.append(f"{context_label} must cite at least one valid citation id")
        return valid

    # Check inline [id] markers inside purpose and notes.
    for field_name, text_val in (("purpose", purpose), ("notes", notes)):
        markers = _citation_marker_ids(text_val)
        _check_id_list(sorted(markers), field_name, required=False)

    requirements: list[dict[str, Any]] = []
    for idx, raw in enumerate(proposal.get("requirements") or (), start=1):
        entry = dict(raw)
        valid_cids = _check_id_list(
            list(entry.get("citation_ids") or ()),
            f"requirements[{idx}]",
            required=True,
        )
        entry["citation_ids"] = valid_cids
        entry["citation_id"] = valid_cids[0] if valid_cids else ""
        requirements.append(entry)

    def _clean_typed(list_key: str) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for idx, raw in enumerate(proposal.get(list_key) or (), start=1):
            entry = dict(raw)
            valid_cids = _check_id_list(
                list(entry.get("citation_ids") or ()),
                f"{list_key}[{idx}]",
                required=False,
            )
            entry["citation_ids"] = valid_cids
            entry["citation_id"] = valid_cids[0] if valid_cids else ""
            out.append(entry)
        return out

    defined_terms = _clean_typed("defined_terms")
    roles = _clean_typed("roles")
    cross_references = _clean_typed("cross_references")
    exceptions = _clean_typed("exceptions")

    governance = dict(proposal.get("governance") or {})
    governance["citation_ids"] = _check_id_list(
        list(governance.get("citation_ids") or ()),
        "governance",
        required=False,
    )

    chunk_id = str(chunk.get("id") or "")
    heading_path = [str(part) for part in chunk.get("heading_path") or [] if str(part)]
    section_ids = [str(sid) for sid in chunk.get("section_ids") or [] if str(sid)]
    section_titles = [str(t) for t in chunk.get("section_titles") or [] if str(t)]
    unit_text_sha = str(chunk.get("unit_text_sha") or "")

    assembled: dict[str, Any] = {
        "chunk_id": chunk_id,
        **({"unit_text_sha": unit_text_sha} if unit_text_sha else {}),
        **({"heading_path": heading_path} if heading_path else {}),
        **({"section_ids": section_ids} if section_ids else {}),
        **({"section_titles": section_titles} if section_titles else {}),
        "document_id": str(document.get("document_id") or ""),
        "pages": [int(page) for page in chunk.get("pages") or []],
        "modality": "text",
        "analysis_profile": "standard",
        "note_format": "typed",
        "derived_text_markdown": "",
        "purpose": purpose,
        "requirements": requirements,
        "defined_terms": defined_terms,
        "roles": roles,
        "cross_references": cross_references,
        "exceptions": exceptions,
        "governance": governance,
        "notes": notes,
        "citations": citations,
    }
    summary_md, audit_notes_md = document_analysis.render_section_note_markdown(assembled)
    assembled["summary_markdown"] = summary_md
    assembled["audit_notes_markdown"] = audit_notes_md

    # Size is a soft target (warn, never fail), per eval §5.4.
    note_chars = document_analysis.section_note_size_characters(assembled)
    if note_chars > document_analysis.SECTION_NOTE_SOFT_CHARACTER_TARGET:
        assembled["soft_size_warning"] = (
            f"Section note exceeded the soft size target ({note_chars:,} > "
            f"{document_analysis.SECTION_NOTE_SOFT_CHARACTER_TARGET:,} characters)."
        )

    prefixed = _prefix_chunk_citations(assembled, _chunk_citation_prefix(chunk_id))
    if errors:
        raise WorkerResponseValidationError(tuple(errors), partial=prefixed)
    return prefixed


def validate_chunk_proposal(
    proposal: Mapping[str, Any],
    request: WorkerRequest,
) -> Mapping[str, Any]:
    """Validate a typed section note (or legacy chunk narrative) against this unit.

    The excerpt check applies strictly against the one unit this worker was
    supplied so a citation cannot be carried over from another unit or invented
    from metadata. Citations are globally prefixed deterministically before
    persistence and reduction.
    """
    chunk = _supplied_chunk(request)
    document = _resolved_item(request, DOCUMENT_METADATA_SOURCE_ID)
    source_sha1 = str(document.get("source_sha1") or "")
    if not source_sha1:
        raise WorkerContractError("The supplied document metadata has no source hash.")
    if str(proposal.get("note_format") or "") == "typed" or (
        "purpose" in proposal and "summary_markdown" not in proposal
    ):
        return _validate_typed_section_note_proposal(
            proposal, chunk, document, source_sha1
        )
    try:
        validated = document_analysis.validate_analysis_map(
            dict(proposal), [dict(chunk)], source_sha1
        )
    except ValueError as error:
        raise WorkerResponseValidationError(str(error)) from error
    chunk_id = str(chunk.get("id") or "")
    heading_path = [str(part) for part in chunk.get("heading_path") or [] if str(part)]
    section_ids = [str(sid) for sid in chunk.get("section_ids") or [] if str(sid)]
    section_titles = [str(t) for t in chunk.get("section_titles") or [] if str(t)]
    unit_text_sha = str(chunk.get("unit_text_sha") or "")
    return _bind_and_prefix_citations(
        {
            "chunk_id": chunk_id,
            **({"unit_text_sha": unit_text_sha} if unit_text_sha else {}),
            **({"heading_path": heading_path} if heading_path else {}),
            **({"section_ids": section_ids} if section_ids else {}),
            **({"section_titles": section_titles} if section_titles else {}),
            "document_id": str(document.get("document_id") or ""),
            "pages": [int(page) for page in chunk.get("pages") or []],
            "modality": "text",
            "analysis_profile": "standard",
            "note_format": "legacy_narrative",
            "derived_text_markdown": "",
            "purpose": _first_purpose_from_markdown(validated["summary_markdown"]),
            "requirements": [],
            "defined_terms": [],
            "roles": [],
            "cross_references": [],
            "exceptions": [],
            "governance": {
                **{key: "" for key in _GOVERNANCE_STRING_FIELDS},
                "citation_ids": [],
            },
            "notes": validated["audit_notes_markdown"],
            "summary_markdown": validated["summary_markdown"],
            "audit_notes_markdown": validated["audit_notes_markdown"],
            "citations": validated["citations"],
        },
        _chunk_citation_prefix(chunk_id),
        # What the response declared, so a marker naming a citation the exact
        # check dropped is repaired as the bad excerpt it is, rather than as an
        # id invented out of nothing.
        declared_ids=_supplied_citation_ids(proposal),
    )


def run_chunk_worker(
    request: WorkerRequest,
    gateway: ModelGateway,
    attempt: WorkerAttempt,
    *,
    system: str = CHUNK_SYSTEM,
) -> str:
    """Transform only the supplied chunk and metadata into one model request."""

    chunk = _supplied_chunk(request)
    document = _resolved_item(request, DOCUMENT_METADATA_SOURCE_ID)
    pages = [int(page) for page in (chunk.get("pages") or [chunk["page"]])]
    page_line = (
        f"PAGES: {pages[0]}-{pages[-1]} ({', '.join(str(p) for p in pages)})"
        if len(pages) > 1
        else f"PAGE: {pages[0]}"
    )
    heading_path = [str(part) for part in chunk.get("heading_path") or [] if str(part)]
    section_titles = [str(t) for t in chunk.get("section_titles") or [] if str(t)]
    section_line = (
        f"SECTION PATH: {' > '.join(heading_path)}\n"
        if heading_path
        else ""
    )
    # A unit that packs several sibling sections has no single path; naming
    # them keeps the model from reading the whole unit as its first section.
    if len(section_titles) > 1:
        shown = section_titles[:12]
        more = len(section_titles) - len(shown)
        section_line += (
            "SECTIONS IN THIS UNIT: "
            + "; ".join(shown)
            + (f"; and {more} more" if more else "")
            + "\n"
        )
    # The capability marks the document's first text chunk; that is page 1 only
    # when page 1 carries text. Chunks built before the flag existed fall back
    # to the page test.
    opening = (
        bool(chunk["opening"])
        if "opening" in chunk
        else int(pages[0]) == 1 and int(chunk["start_character"]) == 0
    )
    # No running orientation from earlier chunks. Chunk units are independent
    # semantic units that the scheduler may run concurrently and resume in any
    # order, and a proposal is reusable only when its exact context identity
    # still holds — both of which an accumulating generated preamble would break.
    # The chunk position below is what tells the model whether front matter is
    # expected here.
    user = (
        "DOCUMENT METADATA (context only; not citation evidence):\n"
        f"{json.dumps(document_metadata(document), separators=(",", ":"), default=str)}\n"
        f"SOURCE SHA: {document.get('source_sha1')}\n{page_line}\n"
        f"{section_line}"
        f"CHARACTER RANGE: {chunk['start_character']}..{chunk['end_character']}\n"
        "DOCUMENT OPENING CHUNK: "
        f"{'yes' if opening else 'no'}\n\n"
        f"RAW SOURCE CHUNK:\n{chunk['text']}"
    )
    if attempt.is_repair:
        instruction = (
            "Return one complete corrected JSON object. Preserve every valid "
            "field and preserve freeform Markdown with real newline characters. "
            "Citation text must use the field name `excerpt` and remain "
            "character-for-character in the supplied source chunk."
        )
        user += "\n\n" + _repair_note(attempt, instruction)
        if attempt.previous_response:
            user += "\n\nYOUR PREVIOUS RESPONSE:\n" + attempt.previous_response
    activity = dict(request.activity)
    activity.setdefault(
        "context_metrics",
        {
            "worker_kind": "document_chunk_analysis",
            "total_characters": request.context.supplied_size.characters,
            "estimated_tokens": request.context.supplied_size.estimated_tokens,
            "selected_items": request.context.supplied_size.items,
        },
    )
    return gateway.complete(
        system,
        user,
        activity,
        attempt=attempt.number,
    )


# --------------------------------------------------------------------------- #
# documents.page_transcription
# --------------------------------------------------------------------------- #
_TRANSCRIPTION_REFUSAL_RE = re.compile(
    r"^(?:"
    r"i(?:'m| am)\s+sorry|"
    r"i\s+(?:cannot|can't|am\s+unable\s+to)\s+(?:transcribe|read|process|assist|help|view|see)|"
    r"sorry,?\s+i\s+(?:cannot|can't)|"
    r"as\s+an\s+ai|"
    r"unable\s+to\s+(?:transcribe|read)|"
    r"here\s+is\s+a\s+summary\b|"
    r"this\s+(?:page|image|document)\s+(?:summarizes|contains\s+a\s+summary|appears\s+to\s+be\s+a\s+summary)"
    r")",
    re.IGNORECASE,
)


def _transcribe_response_schema(response: str) -> Mapping[str, Any]:
    payload = _json_object(response)
    return {
        "transcription_markdown": payload.get("transcription_markdown"),
        "blank_page": bool(payload.get("blank_page")),
    }


def validate_transcription_proposal(
    proposal: Mapping[str, Any],
    request: WorkerRequest,
) -> Mapping[str, Any]:
    handles = _supplied_media(request)
    document = _resolved_item(request, DOCUMENT_METADATA_SOURCE_ID)
    blank_page = bool(proposal.get("blank_page"))
    transcription = str(proposal.get("transcription_markdown") or "").strip()
    if not transcription:
        if not blank_page:
            raise WorkerResponseValidationError(
                "Required field was blank: transcription_markdown (set "
                "`blank_page: true` only when the page carries no text or marks)"
            )
    else:
        blank_page = False
        first_line = next(
            (line.strip() for line in transcription.splitlines() if line.strip()),
            "",
        )
        if _TRANSCRIPTION_REFUSAL_RE.match(first_line):
            raise WorkerResponseValidationError(
                "transcription_markdown must contain verbatim page text, not a "
                "refusal or summary."
            )
    page = int(handles[0]["page"])
    return {
        "document_id": str(document.get("document_id") or ""),
        "page": page,
        "transcription_markdown": "" if blank_page else transcription,
        "blank_page": blank_page,
        "prepared_media_set_hash": str(
            handles[0].get("prepared_set_hash") or ""
        ),
    }


def run_transcription_worker(
    request: WorkerRequest,
    gateway: ModelGateway,
    attempt: WorkerAttempt,
) -> str:
    handles = _supplied_media(request)
    document = _resolved_item(request, DOCUMENT_METADATA_SOURCE_ID)
    user = (
        "DOCUMENT METADATA (context only):\n"
        f"{json.dumps(document_metadata(document), separators=(',', ':'), default=str)}\n"
        f"PAGE: {handles[0]['page']}\n"
        "PREPARED PARTS (overview first, then row-major details):\n"
        + json.dumps(
            [
                {
                    key: item.get(key)
                    for key in (
                        "page",
                        "variant",
                        "tile_order",
                        "width",
                        "height",
                        "prepared_sha256",
                    )
                }
                for item in handles
            ],
            default=str,
        )
    )
    if attempt.is_repair:
        user += (
            "\n\nYour previous response could not be used: "
            + "; ".join(attempt.validation_errors)
            + ". Return one JSON object with verbatim `transcription_markdown`."
        )
    activity = dict(request.activity)
    activity.setdefault(
        "context_metrics",
        {
            "worker_kind": "document_page_transcription",
            "total_characters": request.context.supplied_size.characters,
            "estimated_tokens": request.context.supplied_size.estimated_tokens,
            "image_count": request.context.supplied_size.media_items,
            "prepared_bytes": request.context.supplied_size.media_bytes,
            "prepared_pixels": request.context.supplied_size.media_pixels,
            "estimated_image_tokens": (
                request.context.supplied_size.estimated_image_tokens
            ),
        },
    )
    return gateway.complete(
        TRANSCRIBE_SYSTEM,
        user,
        activity,
        attempt=attempt.number,
        media=tuple(handles),
        required_capabilities=("vision",),
    )


# --------------------------------------------------------------------------- #
# documents.analysis_visual_page
# --------------------------------------------------------------------------- #
def _visual_response_schema(response: str) -> Mapping[str, Any]:
    payload = _json_object(response)
    citations = payload.get("citations")
    if not isinstance(citations, list) or any(
        not isinstance(item, dict) for item in citations
    ):
        raise WorkerResponseValidationError("`citations` must be an array of objects")
    return {
        "transcription_markdown": payload.get("transcription_markdown"),
        "summary_markdown": payload.get("summary_markdown"),
        "audit_notes_markdown": payload.get("audit_notes_markdown"),
        "citations": citations,
    }


def _supplied_media(request: WorkerRequest) -> list[dict[str, Any]]:
    handles: list[dict[str, Any]] = []
    for raw in _source_items(request, DOCUMENT_VISUAL_SOURCE_ID):
        item = _plain_json(raw)
        if not isinstance(item, Mapping):
            raise WorkerContractError(
                "Visual document context must supply prepared-media handles."
            )
        handles.append(dict(item))
    if not handles:
        raise WorkerContractError(
            "The visual document worker requires prepared media."
        )
    return sorted(handles, key=lambda item: int(item.get("tile_order") or 0))


def _normalized_region(value: object) -> dict[str, float] | None:
    if value in (None, {}):
        return None
    if not isinstance(value, Mapping):
        raise WorkerResponseValidationError(
            "visual citation region must be an object"
        )
    if set(value) != {"x", "y", "width", "height"}:
        raise WorkerResponseValidationError(
            "visual citation region must contain x, y, width, and height"
        )
    try:
        region = {
            key: float(value[key])
            for key in ("x", "y", "width", "height")
        }
    except (TypeError, ValueError) as error:
        raise WorkerResponseValidationError(
            "visual citation region values must be numeric"
        ) from error
    if (
        region["x"] < 0
        or region["y"] < 0
        or region["width"] <= 0
        or region["height"] <= 0
        or region["x"] + region["width"] > 1.000001
        or region["y"] + region["height"] > 1.000001
    ):
        raise WorkerResponseValidationError(
            "visual citation region must be normalized within the supplied image"
        )
    return region


def validate_visual_proposal(
    proposal: Mapping[str, Any],
    request: WorkerRequest,
) -> Mapping[str, Any]:
    handles = _supplied_media(request)
    document = _resolved_item(request, DOCUMENT_METADATA_SOURCE_ID)
    transcription = str(proposal.get("transcription_markdown") or "").strip()
    try:
        text = document_analysis.validate_analysis_text(dict(proposal))
    except ValueError as error:
        raise WorkerResponseValidationError(str(error)) from error
    if not transcription:
        raise WorkerResponseValidationError(
            "Required analysis field(s) were blank: transcription_markdown"
        )
    by_order = {int(item["tile_order"]): item for item in handles}
    citations: list[dict[str, Any]] = []
    for raw in proposal.get("citations") or []:
        if str(raw.get("kind") or raw.get("evidence_kind") or "") != "visual":
            raise WorkerResponseValidationError(
                "visual map citations must use kind `visual`"
            )
        try:
            page = int(raw.get("page"))
            tile_order = int(raw.get("tile_order"))
        except (TypeError, ValueError) as error:
            raise WorkerResponseValidationError(
                "visual citations require supplied page and tile_order values"
            ) from error
        handle = by_order.get(tile_order)
        if handle is None or int(handle.get("page") or 0) != page:
            raise WorkerResponseValidationError(
                "visual citation refers to an image part that was not supplied"
            )
        description = str(raw.get("description") or "").strip()
        if not description:
            raise WorkerResponseValidationError(
                "visual citation description cannot be blank"
            )
        citations.append(
            {
                "id": str(raw.get("id") or f"V{len(citations) + 1}"),
                "page": page,
                "evidence_kind": "visual",
                "region": _normalized_region(raw.get("region")),
                "description": description,
                "tile_order": tile_order,
                "variant": str(handle.get("variant") or ""),
                "source_sha1": str(document.get("source_sha1") or ""),
                "prepared_sha256": str(handle.get("prepared_sha256") or ""),
                "generated_description": True,
            }
        )
    if not citations:
        raise WorkerResponseValidationError(
            "citations contained no validated visual anchor"
        )
    page = int(handles[0]["page"])
    # An unusable visual citation is rejected above rather than dropped, so
    # nothing is declared here: every id the narrative may name is in the list
    # this proposal carries. The transcription is deliberately not bound — it
    # reproduces the page, and a form's `[Signature]` box is not a marker.
    return _bind_and_prefix_citations(
        {
            "chunk_id": str(
                request.unit_input.get("chunk_id") or f"VISUAL-{page:04d}"
            ),
            "document_id": str(document.get("document_id") or ""),
            "pages": [page],
            "modality": "image",
            "transcription_markdown": transcription,
            "derived_text_markdown": transcription,
            "summary_markdown": text["summary_markdown"],
            "audit_notes_markdown": text["audit_notes_markdown"],
            "citations": citations,
            "prepared_media_set_hash": str(
                handles[0].get("prepared_set_hash") or ""
            ),
        },
        _chunk_citation_prefix("", visual=True, page=page),
    )


def run_visual_worker(
    request: WorkerRequest,
    gateway: ModelGateway,
    attempt: WorkerAttempt,
    *,
    system: str = VISUAL_SYSTEM,
) -> str:
    handles = _supplied_media(request)
    document = _resolved_item(request, DOCUMENT_METADATA_SOURCE_ID)
    user = (
        "DOCUMENT METADATA (context only):\n"
        f"{json.dumps(document_metadata(document), separators=(",", ":"), default=str)}\n"
        f"PAGE/FRAME: {handles[0]['page']}\n"
        "PREPARED PARTS (overview first, then row-major details):\n"
        + json.dumps(
            [
                {
                    key: item.get(key)
                    for key in (
                        "page",
                        "variant",
                        "tile_order",
                        "width",
                        "height",
                        "prepared_sha256",
                    )
                }
                for item in handles
            ],
            default=str,
        )
    )
    if attempt.is_repair:
        user += (
            "\n\nYour previous response could not be used: "
            + "; ".join(attempt.validation_errors)
            + ". Return a complete corrected JSON object."
        )
    activity = dict(request.activity)
    activity.setdefault(
        "context_metrics",
        {
            "worker_kind": "document_visual_page_analysis",
            "total_characters": request.context.supplied_size.characters,
            "estimated_tokens": request.context.supplied_size.estimated_tokens,
            "image_count": request.context.supplied_size.media_items,
            "prepared_bytes": request.context.supplied_size.media_bytes,
            "prepared_pixels": request.context.supplied_size.media_pixels,
            "estimated_image_tokens": (
                request.context.supplied_size.estimated_image_tokens
            ),
        },
    )
    return gateway.complete(
        system,
        user,
        activity,
        attempt=attempt.number,
        media=tuple(handles),
        required_capabilities=("vision",),
    )


# --------------------------------------------------------------------------- #
# documents.analysis_reduction (P9.6)
# --------------------------------------------------------------------------- #
def _group_merge_response_schema(response: str) -> Mapping[str, Any]:
    payload = _json_object(response)
    return {
        "summary_markdown": payload.get("summary_markdown"),
        "audit_notes_markdown": payload.get("audit_notes_markdown"),
    }


def _reduction_response_schema(response: str) -> Mapping[str, Any]:
    payload = _json_object(response)
    return {
        "abstract_markdown": payload.get("abstract_markdown"),
        "summary_markdown": payload.get("summary_markdown"),
        "audit_notes_markdown": payload.get("audit_notes_markdown"),
    }


def _supplied_chunk_analyses(request: WorkerRequest) -> list[dict[str, Any]]:
    """The chunk proposals supplied to this reduction, in source page order.

    Page order, not chunk-id order: a string sort of ids puts every visual
    page after every text chunk (see ``document_analysis.analysis_order_key``).
    """

    analyses: list[dict[str, Any]] = []
    for raw in _source_items(request, CHUNK_ANALYSES_SOURCE_ID):
        item = _plain_json(raw)
        if not isinstance(item, Mapping):
            raise WorkerContractError("Chunk analysis context must supply objects.")
        analyses.append(dict(item))
    if not analyses:
        raise WorkerContractError(
            "The document reduction worker requires at least one chunk analysis."
        )
    return sorted(analyses, key=document_analysis.analysis_order_key)


def validate_reduction_proposal(
    proposal: Mapping[str, Any],
    request: WorkerRequest,
) -> Mapping[str, Any]:
    """Require both human-facing fields and carry the supplied citations through.

    Citations are not re-derived here: the reduction sees no raw source, so the
    only citations it may carry are exactly the ones the map worker already bound
    to a supplied chunk. Anything else would be a claim about text this worker
    never saw — including a marker in its own prose naming an id no chunk
    carries.
    """
    analyses = _supplied_chunk_analyses(request)
    try:
        validated = document_analysis.validate_analysis_text(dict(proposal))
    except ValueError as error:
        raise WorkerResponseValidationError(str(error)) from error
    citations: list[dict[str, Any]] = []
    seen_citation_ids: set[str] = set()
    for analysis in analyses:
        for citation in analysis.get("citations") or []:
            if not isinstance(citation, Mapping):
                continue
            item = dict(citation)
            cid = str(item.get("id") or "")
            if cid and cid in seen_citation_ids:
                continue
            if cid:
                seen_citation_ids.add(cid)
            citations.append(item)
    # Always derive ``derived_text_markdown`` deterministically from the
    # supplied chunks rather than accepting model-authored prose. Merge and
    # reduction turns see no raw images, so any text they wrote here would
    # duplicate ``summary_markdown``/``audit_notes_markdown``, double level-1
    # group digest sizes against the 60k level-2 budget, and falsely trigger
    # ``derived_text_index_sha`` search staleness on text-only documents.
    derived = "\n\n".join(
        str(analysis.get("derived_text_markdown") or "").strip()
        for analysis in analyses
        if str(analysis.get("derived_text_markdown") or "").strip()
    )
    abstract = str(validated.get("abstract_markdown") or "").strip()
    # The reduction is asked to preserve the markers it was given, and a
    # consolidation that renumbers or carries over one the chunks never bound
    # writes exactly the same broken promise the map worker is held to. Every
    # id it may use is in the citations above, so nothing is declared here.
    result: dict[str, Any] = {
        "derived_text_markdown": derived,
        "summary_markdown": validated["summary_markdown"],
        "audit_notes_markdown": validated["audit_notes_markdown"],
        "citations": citations,
        "chunk_ids": [
            str(analysis.get("chunk_id") or "") for analysis in analyses
        ],
    }
    if abstract:
        result["abstract_markdown"] = abstract
    return _narrative_bound_to_citations(result)


def _optional_document_outline(request: WorkerRequest) -> Mapping[str, Any] | None:
    items = _source_items(request, DOCUMENT_OUTLINE_SOURCE_ID)
    if items and isinstance(items[0], Mapping):
        return _plain_json(items[0])
    return None


def validate_group_merge_proposal(
    proposal: Mapping[str, Any],
    request: WorkerRequest,
) -> Mapping[str, Any]:
    """Validate one intermediate group digest against its supplied chunk analyses."""

    validated = validate_reduction_proposal(proposal, request)
    analyses = _supplied_chunk_analyses(request)
    group_id = str(request.unit_input.get("group_id") or "G-0001")
    pages = sorted(
        {
            int(page)
            for analysis in analyses
            for page in analysis.get("pages") or []
        }
    )
    modality = (
        "image"
        if analyses and all(analysis.get("modality") == "image" for analysis in analyses)
        else "text"
    )
    section_titles = [
        str(title).strip()
        for title in request.unit_input.get("section_titles") or []
        if str(title or "").strip()
    ]
    parent_path = [
        str(part).strip()
        for part in request.unit_input.get("parent_path") or []
        if str(part or "").strip()
    ]
    digest: dict[str, Any] = {
        **dict(validated),
        "chunk_id": group_id,
        "group_id": group_id,
        "pages": pages,
        "modality": modality,
    }
    if section_titles:
        digest["section_titles"] = section_titles
    if parent_path:
        digest["heading_path"] = parent_path
    return digest


def run_group_merge_worker(
    request: WorkerRequest,
    gateway: ModelGateway,
    attempt: WorkerAttempt,
    *,
    system: str = GROUP_MERGE_SYSTEM,
) -> str:
    """Transform one outline-aligned range of chunk analyses into a group-merge request."""

    document = _resolved_item(request, DOCUMENT_METADATA_SOURCE_ID)
    outline = _optional_document_outline(request)
    analyses = _supplied_chunk_analyses(request)
    pages = sorted(
        {
            int(page)
            for analysis in analyses
            for page in analysis.get("pages") or []
        }
    )
    page_span = (
        f"{pages[0]}-{pages[-1]}" if len(pages) > 1 else (str(pages[0]) if pages else "")
    )
    section_titles = [
        str(title).strip()
        for title in request.unit_input.get("section_titles") or []
        if str(title or "").strip()
    ]
    parent_path = [
        str(part).strip()
        for part in request.unit_input.get("parent_path") or []
        if str(part or "").strip()
    ]
    parts = [
        "DOCUMENT METADATA (context only; not citation evidence):\n"
        f"{json.dumps(document_metadata(document), separators=(',', ':'), default=str)}"
    ]
    if outline:
        parts.append(
            "DOCUMENT OUTLINE (headings and page structure; context only):\n"
            f"{json.dumps(outline, separators=(',', ':'), default=str)}"
        )
    parts.append(f"GROUP ID: {request.unit_input.get('group_id') or 'G-0001'}")
    if parent_path:
        parts.append(f"SECTION PATH: {' > '.join(parent_path)}")
    if section_titles:
        parts.append(f"SECTIONS COVERED: {'; '.join(section_titles)}")
    parts.append(f"PAGES COVERED: {page_span}")
    parts.append(f"GENERATED CHUNK ANALYSES:\n{json.dumps(analyses, default=str)}")
    user = "\n".join(parts)
    if attempt.is_repair:
        user += (
            "\n\nYour previous response could not be used: "
            + "; ".join(attempt.validation_errors)
            + ". Return a complete corrected JSON object."
        )
    activity = dict(request.activity)
    activity.setdefault(
        "context_metrics",
        {
            "worker_kind": "document_analysis_group_merge",
            "total_characters": request.context.supplied_size.characters,
            "estimated_tokens": request.context.supplied_size.estimated_tokens,
            "selected_items": request.context.supplied_size.items,
        },
    )
    return gateway.complete(
        system, user, activity, attempt=attempt.number
    )


def run_reduction_worker(
    request: WorkerRequest,
    gateway: ModelGateway,
    attempt: WorkerAttempt,
    *,
    system: str = REDUCTION_SYSTEM,
) -> str:
    """Transform only the supplied chunk analyses into one model request."""

    document = _resolved_item(request, DOCUMENT_METADATA_SOURCE_ID)
    outline = _optional_document_outline(request)
    analyses = _supplied_chunk_analyses(request)
    parts = [
        "DOCUMENT METADATA (context only; not citation evidence):\n"
        f"{json.dumps(document_metadata(document), separators=(',', ':'), default=str)}"
    ]
    if outline:
        parts.append(
            "DOCUMENT OUTLINE (headings and page structure; context only):\n"
            f"{json.dumps(outline, separators=(',', ':'), default=str)}"
        )
    parts.append(f"GENERATED CHUNK ANALYSES:\n{json.dumps(analyses, default=str)}")
    user = "\n".join(parts)
    if attempt.is_repair:
        user += (
            "\n\nYour previous response could not be used: "
            + "; ".join(attempt.validation_errors)
            + ". Return a complete corrected JSON object."
        )
    activity = dict(request.activity)
    activity.setdefault(
        "context_metrics",
        {
            "worker_kind": "document_analysis_reduction",
            "total_characters": request.context.supplied_size.characters,
            "estimated_tokens": request.context.supplied_size.estimated_tokens,
            "selected_items": request.context.supplied_size.items,
        },
    )
    return gateway.complete(system, user, activity, attempt=attempt.number)


CHUNK_RESPONSE_SCHEMA = WorkerResponseSchema(
    schema_id="documents.analysis_chunk.response",
    schema_hash=_sha256_text(
        "document-chunk-response:v4:typed-section-note-and-citations"
    ),
    validator=_chunk_response_schema,
)
CHUNK_WORKER = WorkerDefinition(
    worker_id=CHUNK_WORKER_ID,
    prompt_hash=_sha256_text(CHUNK_SYSTEM),
    response_schema=CHUNK_RESPONSE_SCHEMA,
    repair_policy=WorkerRepairPolicy(
        max_repair_attempts=1,
        guidance_hash=_sha256_text(
            "Repair the document chunk analysis against the supplied chunk text "
            "and its exact excerpts."
        ),
    ),
    implementation=run_chunk_worker,
    semantic_validator=validate_chunk_proposal,
)

TRANSCRIBE_RESPONSE_SCHEMA = WorkerResponseSchema(
    schema_id="documents.page_transcription.response",
    schema_hash=_sha256_text(
        "document-page-transcription-response:v1:transcription-markdown"
    ),
    validator=_transcribe_response_schema,
)
TRANSCRIBE_WORKER = WorkerDefinition(
    worker_id=TRANSCRIBE_WORKER_ID,
    prompt_hash=_sha256_text(TRANSCRIBE_SYSTEM),
    response_schema=TRANSCRIBE_RESPONSE_SCHEMA,
    repair_policy=WorkerRepairPolicy(
        max_repair_attempts=1,
        guidance_hash=_sha256_text(
            "Repair the page transcription so it returns verbatim Markdown text "
            "from the supplied page image parts."
        ),
    ),
    implementation=run_transcription_worker,
    required_model_capabilities=("vision",),
    semantic_validator=validate_transcription_proposal,
)


VISUAL_RESPONSE_SCHEMA = WorkerResponseSchema(
    schema_id="documents.analysis_visual_page.response",
    schema_hash=_sha256_text(
        "document-visual-page-response:v1:transcription-summary-notes-visual-citations"
    ),
    validator=_visual_response_schema,
)
VISUAL_WORKER = WorkerDefinition(
    worker_id=VISUAL_WORKER_ID,
    prompt_hash=_sha256_text(VISUAL_SYSTEM),
    response_schema=VISUAL_RESPONSE_SCHEMA,
    repair_policy=WorkerRepairPolicy(
        max_repair_attempts=1,
        guidance_hash=_sha256_text(
            "Repair the visual analysis against only the supplied prepared image parts."
        ),
    ),
    implementation=run_visual_worker,
    required_model_capabilities=("vision",),
    semantic_validator=validate_visual_proposal,
)


GROUP_MERGE_RESPONSE_SCHEMA = WorkerResponseSchema(
    schema_id="documents.analysis_group_merge.response",
    schema_hash=_sha256_text(
        "document-group-merge-response:json-object-with-summary-notes"
    ),
    validator=_group_merge_response_schema,
)
GROUP_MERGE_WORKER = WorkerDefinition(
    worker_id=GROUP_MERGE_WORKER_ID,
    prompt_hash=_sha256_text(GROUP_MERGE_SYSTEM),
    response_schema=GROUP_MERGE_RESPONSE_SCHEMA,
    repair_policy=WorkerRepairPolicy(
        max_repair_attempts=1,
        guidance_hash=_sha256_text(
            "Repair the document group digest against the supplied chunk analyses."
        ),
    ),
    implementation=run_group_merge_worker,
    semantic_validator=validate_group_merge_proposal,
)


REDUCTION_RESPONSE_SCHEMA = WorkerResponseSchema(
    schema_id="documents.analysis_reduction.response",
    schema_hash=_sha256_text("document-reduction-response:json-object-with-summary-notes"),
    validator=_reduction_response_schema,
)
REDUCTION_WORKER = WorkerDefinition(
    worker_id=REDUCTION_WORKER_ID,
    prompt_hash=_sha256_text(REDUCTION_SYSTEM),
    response_schema=REDUCTION_RESPONSE_SCHEMA,
    repair_policy=WorkerRepairPolicy(
        max_repair_attempts=1,
        guidance_hash=_sha256_text(
            "Repair the document reduction against the supplied chunk analyses."
        ),
    ),
    implementation=run_reduction_worker,
    semantic_validator=validate_reduction_proposal,
)

WORKERS.register(CHUNK_WORKER)
WORKERS.register(TRANSCRIBE_WORKER)
WORKERS.register(VISUAL_WORKER)
WORKERS.register(GROUP_MERGE_WORKER)
WORKERS.register(REDUCTION_WORKER)


# --------------------------------------------------------------------------- #
# document category
# --------------------------------------------------------------------------- #
CATEGORY_WORKER_ID = "documents.category"
DOCUMENT_CATEGORY_SOURCE_ID = "document_category"

#: The five values, in the order the prompt presents them: planning material
#: first, evidence last, so the partition reads as a partition.
CATEGORY_VALUES = ("regulation", "policy", "minutes", "background", "evidence")

CATEGORY_SYSTEM = f"""[agent:document_category]
Say what the supplied document is *to an audit* — one of five values.

  regulation  rules imposed on the entity from outside it: a law, an act, a
              regulator's or central bank's regulation, circular, directive or
              prudential framework, a code issued by a standard setter
  policy      how the entity says it should operate: a policy, a procedure, a
              manual, an authority or approval matrix, a delegation of
              authority, a signature schedule
  minutes     minuted decisions of a governing body: board or committee
              minutes, a resolution
  background  any other planning material: a contract or agreement, a prior
              audit report, correspondence, an org chart, a briefing
  evidence    a record of one transaction or one step in it: an invoice, a
              purchase order, a goods receipt, a payslip, a timesheet, a
              payment instruction, a dealing ticket, a counterparty
              confirmation, a bank statement, a bill of lading, a journal
              voucher, a tax payment receipt

The split that matters is the last one against the first four. Regulation,
policy, minutes and background describe how the entity operates or must operate,
and are read as prose that an auditor plans against. Evidence is a record of something that happened, and is
read under fields as material for a test.

Three traps:

  - Classify by what the document *is*, not what it is about. An approval matrix
    setting payment limits is policy, not evidence, however many transactions it
    governs. A memo discussing an invoice is background; the invoice is evidence.
  - A document naming one transaction is evidence even where its form looks
    administrative — a letter confirming one deal is evidence, a letter setting
    out how deals are confirmed is policy.
  - Regulation is decided by who issued it, not by its subject. The regulator's
    own text is regulation; the entity's procedure for complying with it, or a
    policy that quotes it, is policy. A letter from a regulator about the
    entity's own position is background.

You are shown the opening page only. That is where a document states what it is.

{{JSON_RULES_PLACEHOLDER}}
Keys:
  category    one of "regulation", "policy", "minutes", "background", "evidence"
  confidence  "high" | "medium" | "low"
  rationale   one sentence naming what in the text decided it"""
CATEGORY_SYSTEM = CATEGORY_SYSTEM.replace(
    "{JSON_RULES_PLACEHOLDER}", f"{JSON_RULES} {LANGUAGE_RULES}"
)


def _category_response_schema(response: str) -> Mapping[str, Any]:
    payload = decode_json_response(response)
    if not isinstance(payload, Mapping):
        raise WorkerResponseValidationError("The category response must be an object.")
    value = str(payload.get("category") or "").strip().lower()
    if value not in CATEGORY_VALUES:
        raise WorkerResponseValidationError(
            "category must be one of " + ", ".join(CATEGORY_VALUES) + "."
        )
    confidence = str(payload.get("confidence") or "").strip()
    if confidence not in {"high", "medium", "low"}:
        raise WorkerResponseValidationError(
            "confidence must be one of high, medium, low."
        )
    return {
        "category": value,
        "confidence": confidence,
        "rationale": str(payload.get("rationale") or "").strip(),
    }


def run_category_worker(
    request: WorkerRequest,
    gateway: ModelGateway,
    attempt: WorkerAttempt,
) -> str:
    """Send one document's opening page and nothing else.

    Deliberately not shown the type catalog. The bucket decides which prompt runs
    next and nothing more, and a worker holding the catalog would be invited to
    answer the type question early — under a partition that has not been settled
    yet, which is the order this stage exists to establish.
    """

    payload = {
        "document_id": str(request.unit_input.get("document_id") or ""),
        "title": str(request.unit_input.get("title") or ""),
        "text": str(request.unit_input.get("text") or ""),
    }
    user = json.dumps(payload, separators=(",", ":"), default=str)
    if attempt.is_repair:
        user += (
            "\n\nYour previous response could not be used: "
            + "; ".join(attempt.validation_errors)
            + ". Return a complete corrected JSON object."
        )
    activity = dict(request.activity)
    activity.setdefault(
        "context_metrics",
        {
            "worker_kind": "document_category",
            "total_characters": request.context.supplied_size.characters,
            "estimated_tokens": request.context.supplied_size.estimated_tokens,
            "selected_items": request.context.supplied_size.items,
        },
    )
    return gateway.complete(CATEGORY_SYSTEM, user, activity, attempt=attempt.number)


CATEGORY_RESPONSE_SCHEMA = WorkerResponseSchema(
    schema_id="documents.category.response",
    schema_hash=_sha256_text("documents-category-response:category-confidence-rationale"),
    validator=_category_response_schema,
)
CATEGORY_WORKER = WorkerDefinition(
    worker_id=CATEGORY_WORKER_ID,
    # The whole prompt is module-level: unlike the type catalog, the five values
    # are the same in every workspace, so nothing about this question varies per
    # engagement and the prompt hash covers all of it.
    prompt_hash=_sha256_text(CATEGORY_SYSTEM),
    response_schema=CATEGORY_RESPONSE_SCHEMA,
    repair_policy=WorkerRepairPolicy(
        max_repair_attempts=1,
        guidance_hash=_sha256_text("Repair the document category against the five values."),
    ),
    implementation=run_category_worker,
)

WORKERS.register(CATEGORY_WORKER)


# --------------------------------------------------------------------------- #
# document type classification
# --------------------------------------------------------------------------- #
CLASSIFY_WORKER_ID = "documents.classification"
DOCUMENT_CLASSIFICATION_SOURCE_ID = "document_classification"


def _classification_system(catalog: str) -> str:
    return f"""[agent:document_classification]
Name what the supplied document *is*, choosing one id from the catalog below.

Classify by form, not by subject. A purchase order attached to an email is a
purchase_order; the email is correspondence. A document about a payroll dispute
is not a payslip.

Where direction is ambiguous, resolve it from the entity being audited: a demand
for payment addressed *to* the entity is a vendor_invoice; one issued *by* the
entity is a sales_invoice. If the text alone cannot settle it, answer other and
say why rather than guessing.

A document carrying several records — a scanned bundle, a voucher pack — takes
the id of its principal record.

You are shown the opening page only. That is where a document states what it is;
do not infer a type from what a document of some type usually goes on to contain.

{JSON_RULES} {LANGUAGE_RULES}
Keys:
  document_type   one id from the catalog, exactly as written
  document_type_other  short name for the document, required only when the id is
                  other, omitted otherwise
  confidence      "high" | "medium" | "low"
  rationale       one sentence naming what in the text decided it

Catalog:
{catalog}"""


def _classification_response_schema(response: str) -> Mapping[str, Any]:
    payload = decode_json_response(response)
    if not isinstance(payload, Mapping):
        raise WorkerResponseValidationError("The classification response must be an object.")
    document_type = str(payload.get("document_type") or "").strip()
    if not document_type:
        raise WorkerResponseValidationError("The response must name a document_type.")
    confidence = str(payload.get("confidence") or "").strip()
    if confidence not in {"high", "medium", "low"}:
        raise WorkerResponseValidationError(
            "confidence must be one of high, medium, low."
        )
    other = str(payload.get("document_type_other") or "").strip()
    return {
        "document_type": document_type,
        "document_type_other": other,
        "confidence": confidence,
        "rationale": str(payload.get("rationale") or "").strip(),
    }


def validate_classification_proposal(
    proposal: Mapping[str, Any], request: WorkerRequest
) -> Mapping[str, Any]:
    """Check the label against the catalog this unit was actually offered.

    The selectable ids travel on the unit input rather than being read from the
    global catalog here, because a workspace's coined types are part of what the
    prompt offered. Validating against a different list than the model was shown
    would reject a correct answer.
    """

    selectable = {
        str(value) for value in (request.unit_input.get("selectable_types") or [])
    }
    document_type = str(proposal.get("document_type") or "")
    if selectable and document_type not in selectable:
        raise WorkerResponseValidationError(
            f"'{document_type}' is not one of the offered document types."
        )
    if document_type == "other" and not str(proposal.get("document_type_other") or ""):
        raise WorkerResponseValidationError(
            "An 'other' classification must name what the document is."
        )
    if document_type != "other" and proposal.get("document_type_other"):
        # A named id plus free text is two answers. Dropping the text keeps the
        # stored assignment single-valued rather than leaving a second opinion
        # attached to it.
        proposal = {**proposal, "document_type_other": ""}
    return proposal


def run_classification_worker(
    request: WorkerRequest,
    gateway: ModelGateway,
    attempt: WorkerAttempt,
) -> str:
    """Send one document's opening page and the offered catalog."""

    payload = {
        "document_id": str(request.unit_input.get("document_id") or ""),
        "title": str(request.unit_input.get("title") or ""),
        "text": str(request.unit_input.get("text") or ""),
    }
    user = json.dumps(payload, separators=(",", ":"), default=str)
    if attempt.is_repair:
        user += (
            "\n\nYour previous response could not be used: "
            + "; ".join(attempt.validation_errors)
            + ". Return a complete corrected JSON object."
        )
    activity = dict(request.activity)
    activity.setdefault(
        "context_metrics",
        {
            "worker_kind": "document_classification",
            "total_characters": request.context.supplied_size.characters,
            "estimated_tokens": request.context.supplied_size.estimated_tokens,
            "selected_items": request.context.supplied_size.items,
        },
    )
    catalog = str(request.unit_input.get("catalog") or "")
    return gateway.complete(
        _classification_system(catalog), user, activity, attempt=attempt.number
    )


CLASSIFY_RESPONSE_SCHEMA = WorkerResponseSchema(
    schema_id="documents.classification.response",
    schema_hash=_sha256_text(
        "documents-classification-response:document_type-confidence-rationale"
    ),
    validator=_classification_response_schema,
)
CLASSIFY_WORKER = WorkerDefinition(
    worker_id=CLASSIFY_WORKER_ID,
    # The catalog is per-workspace, so it cannot be part of a module-level prompt
    # hash. What is hashed is the instruction text around it; the offered ids
    # travel on the unit input and are covered by the unit's own input hash,
    # which is what re-expands a unit when a coined type changes the catalog.
    prompt_hash=_sha256_text(_classification_system("<catalog>")),
    response_schema=CLASSIFY_RESPONSE_SCHEMA,
    repair_policy=WorkerRepairPolicy(
        max_repair_attempts=1,
        guidance_hash=_sha256_text(
            "Repair the document classification against the offered catalog ids."
        ),
    ),
    implementation=run_classification_worker,
    semantic_validator=validate_classification_proposal,
)

WORKERS.register(CLASSIFY_WORKER)


# --------------------------------------------------------------------------- #
# shared field vocabularies
# --------------------------------------------------------------------------- #
# The schema store's vocabularies, restated here as ordered tuples because a
# provider enum needs an order and a frozenset has none. ``_schema_field`` is
# what a declared descriptor is validated against at the worker boundary, and
# ``document_schemas.validate_fields`` re-validates the accumulated master at
# commit — same roles, same value types, same errors, one definition each.
_FIELD_ROLES = ("identifier", "party", "attribute", "control")
_VALUE_TYPES = ("identifier", "date", "amount", "number", "text", "boolean")
_FIELD_SCOPES = ("record", "document")
_NUMERIC_VALUE_TYPES = frozenset({"amount", "number"})


def _schema_field(raw: object, label: str) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise WorkerResponseValidationError(f"{label} must be an object.")
    name = str(raw.get("name") or "").strip()
    if not name:
        raise WorkerResponseValidationError(f"{label} needs a name.")
    role = str(raw.get("role") or "").strip()
    if role not in _FIELD_ROLES:
        raise WorkerResponseValidationError(f"{label} has an unsupported role '{role}'.")
    value_type = str(raw.get("value_type") or "").strip()
    if value_type not in _VALUE_TYPES:
        raise WorkerResponseValidationError(
            f"{label} has an unsupported value_type '{value_type}'."
        )
    cardinality = str(raw.get("cardinality") or "one").strip()
    if cardinality not in {"one", "many"}:
        raise WorkerResponseValidationError(
            f"{label} has an unsupported cardinality '{cardinality}'."
        )
    confidence = str(raw.get("confidence") or "medium").strip()
    if confidence not in {"high", "medium", "low"}:
        raise WorkerResponseValidationError(
            f"{label} has an unsupported confidence '{confidence}'."
        )
    verbatim = raw.get("verbatim", True)
    if not isinstance(verbatim, bool):
        raise WorkerResponseValidationError(f"{label} needs a boolean verbatim.")
    scope = str(raw.get("scope") or "record").strip()
    if scope not in _FIELD_SCOPES:
        raise WorkerResponseValidationError(
            f"{label} has an unsupported scope '{scope}'."
        )
    field = {
        "name": name,
        "role": role,
        "value_type": value_type,
        "cardinality": cardinality,
        "verbatim": verbatim,
        "confidence": confidence,
        "label": str(raw.get("label") or "").strip(),
    }
    # Written only when it says something, as ``document_schemas`` stores it.
    if scope == "document":
        field["scope"] = scope
    return field


# --------------------------------------------------------------------------- #
# schema-guided extraction
# --------------------------------------------------------------------------- #
STRUCTURED_WORKER_ID = "documents.analysis_structured"
DOCUMENT_STRUCTURED_SOURCE_ID = "document_structured_chunk"


def schema_descriptor(document_type: str, fields: Iterable[Mapping[str, Any]]) -> str:
    """Render one type's frozen schema as prompt text.

    The schema goes into the prompt verbatim, which is what keeps the staleness
    interlock exact: a re-derived schema moves this text, the prompt hash, and
    with it the execution identity, so no proposal built against the old fields
    can be reused under the new ones. It is the same property the pack
    descriptor had, with the vocabulary now coming from the engagement rather
    than from code.
    """

    lines = [f"DOCUMENT TYPE {document_type}", "Fields this type carries:"]
    for field in fields:
        parts = [
            f"  {field.get('name')} — {field.get('value_type')}",
            f"role {field.get('role')}",
        ]
        if str(field.get("cardinality") or "one") == "many":
            parts.append("may appear more than once")
        if not bool(field.get("verbatim", True)):
            parts.append("interpretive; needs no excerpt")
        lines.append("; ".join(parts))
    return "\n".join(lines)


def _structured_system(descriptor: str) -> str:
    return f"""[agent:document_analysis_structured]
Extract what this chunk states, using the fields this document type carries.

Report only what the chunk says. Do not infer a value from a filename, from
metadata, or from what a document of this type usually contains. A field the
chunk does not state is simply absent — never guess one to fill the schema.

{descriptor}

records is an array. Each entry is one record the chunk carries, with:
  fields — the schema fields this record states, as
    {{"name": a field name above, "entry": 1-based ordinal when the field may
      appear more than once, "value": the value exactly as printed,
      "citation": the id of a citation showing it}}
  additional_fields — facts the record states that no field above can hold, as
    {{"name": lower_snake_case, "value_type": one of identifier, date, amount,
      number, text, boolean, "value", "citation"}}

Use additional_fields rather than forcing a fact into a field that does not mean
it. A value put under the wrong name is worse than one recorded outside the
schema: the schema can be widened later, a mislabelled value cannot be found.

Return an empty records array when this chunk carries no record at all. Never
invent a record to fill it.

citations is an array of objects with id, page, and a short exact `excerpt`
copied verbatim from this chunk. Every excerpt must appear character for
character — do not join separate lines, tidy spacing, or paraphrase. Quote the
line carrying the fact and no more: at most {CITATION_EXCERPT_LINES} lines and
{CITATION_EXCERPT_CHARACTERS} characters. Quoting the whole chunk once and
citing it everywhere anchors nothing and is rejected.

Every value you report must carry a citation, except a field marked
interpretive above — those are your reading of the record and routinely use a
word it never prints.

audit_notes records observations visible on the face of the document — a missing
signature or date, an unreferenced attachment, an internal inconsistency, an
alteration, an incomplete field. State the observation and why it matters. Do
not conclude that a control operated or failed. Return an empty array when there
is no such observation.

{JSON_RULES} {LANGUAGE_RULES}"""


def _structured_value(raw: object, label: str, *, extra: bool) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise WorkerResponseValidationError(f"{label} must be an object.")
    name = str(raw.get("name") or "").strip()
    if not name:
        raise WorkerResponseValidationError(f"{label} needs a name.")
    value = raw.get("value")
    if value is None or str(value).strip() == "":
        raise WorkerResponseValidationError(f"{label} needs a value.")
    entry = raw.get("entry", 1)
    if isinstance(entry, bool) or not isinstance(entry, int) or entry < 1:
        raise WorkerResponseValidationError(f"{label} needs a positive integer entry.")
    record = {
        "name": name,
        "entry": entry,
        # The value as printed. Normalization is applied server-side: asking a
        # model to also return a derived form adds no evidence and one failure
        # mode.
        "value": str(value),
        "citation": str(raw.get("citation") or "").strip(),
    }
    if extra:
        value_type = str(raw.get("value_type") or "text").strip()
        if value_type not in _VALUE_TYPES:
            raise WorkerResponseValidationError(
                f"{label} has an unsupported value_type '{value_type}'."
            )
        record["value_type"] = value_type
    return record


def _structured_response_schema(response: str) -> Mapping[str, Any]:
    payload = decode_json_response(response)
    if not isinstance(payload, Mapping):
        raise WorkerResponseValidationError("The extraction response must be an object.")
    raw_records = payload.get("records")
    if not isinstance(raw_records, list):
        raise WorkerResponseValidationError("The response must carry a records array.")
    records = []
    for index, raw in enumerate(raw_records):
        if not isinstance(raw, Mapping):
            raise WorkerResponseValidationError(f"records[{index}] must be an object.")
        fields = [
            _structured_value(item, f"records[{index}].fields[{position}]", extra=False)
            for position, item in enumerate(raw.get("fields") or [])
        ]
        additional = [
            _structured_value(
                item, f"records[{index}].additional_fields[{position}]", extra=True
            )
            for position, item in enumerate(raw.get("additional_fields") or [])
        ]
        if not fields and not additional:
            raise WorkerResponseValidationError(
                f"records[{index}] states nothing; omit it rather than returning it empty."
            )
        records.append({"fields": fields, "additional_fields": additional})
    return {
        "analysis_profile": "structured",
        "records": records,
        "audit_notes": list(payload.get("audit_notes") or []),
        "citations": list(payload.get("citations") or []),
    }


STRUCTURED_SUBMISSION_TOOL = "submit_structured_extraction"


def _structured_submission_tool(field_names: Sequence[str]) -> dict[str, Any]:
    """The provider-enforced shape for one schema-guided extraction.

    The analysis workers have had this since they were written; the document
    workers were given the pieces — ``_citation_submission_tool``,
    ``_submission_response`` — and never wired to them, which is why they are
    the family that returns unparseable JSON. Asking in prose for an object and
    validating it afterwards leaves a bare token where a value belongs, or a
    stray colon between two keys, entirely possible; both were observed here,
    and each cost a document its whole repair allowance.

    ``name`` is an enum of this type's own fields, so "names a field this type
    does not carry" stops being a thing the model can do rather than a thing
    the validator catches. ``additional_fields`` keeps a free name on purpose —
    it exists precisely for facts the schema has no room for.
    """

    stated = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "enum": list(field_names)},
            "entry": {"type": "integer", "minimum": 1},
            "value": {"type": "string", "minLength": 1},
            # Required, and empty where the field is interpretive: demanding a
            # quote for a value the document never prints is unsatisfiable, and
            # that judgement belongs to the schema rather than to this shape.
            "citation": {"type": "string"},
        },
        "required": ["name", "entry", "value", "citation"],
        "additionalProperties": False,
    }
    escaped = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "minLength": 1},
            "value_type": {"type": "string", "enum": list(_VALUE_TYPES)},
            "entry": {"type": "integer", "minimum": 1},
            "value": {"type": "string", "minLength": 1},
            "citation": {"type": "string", "minLength": 1},
        },
        "required": ["name", "value_type", "entry", "value", "citation"],
        "additionalProperties": False,
    }
    return {
        "type": "function",
        "function": {
            "name": STRUCTURED_SUBMISSION_TOOL,
            "description": (
                "Submit every record this chunk states, under the fields this "
                "document type carries. Submit an empty records array only "
                "when the chunk states no record at all."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "records": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "fields": {"type": "array", "items": stated},
                                "additional_fields": {
                                    "type": "array",
                                    "items": escaped,
                                },
                            },
                            "required": ["fields", "additional_fields"],
                            "additionalProperties": False,
                        },
                    },
                    "citations": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "id": {"type": "string", "minLength": 1},
                                "page": {"type": "integer", "minimum": 1},
                                "excerpt": {
                                    "type": "string",
                                    "minLength": 1,
                                    "maxLength": CITATION_EXCERPT_CHARACTERS,
                                },
                            },
                            "required": ["id", "page", "excerpt"],
                            "additionalProperties": False,
                        },
                    },
                    "audit_notes": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["records", "citations", "audit_notes"],
                "additionalProperties": False,
            },
        },
    }


def _supplied_structured_chunk(request: WorkerRequest) -> Mapping[str, Any]:
    """The one chunk this extraction was scoped to, with its text.

    ``document_structured_chunk_scope`` supplies exactly this, and the preset
    budgets it above the chunk size so a citation can never bind to text the
    worker only saw truncated. Raising when it is absent keeps that a contract
    rather than a silently empty extraction.
    """

    chunk = _resolved_item(request, DOCUMENT_STRUCTURED_SOURCE_ID)
    if not str(chunk.get("text") or ""):
        raise WorkerContractError(
            "The supplied structured chunk carries no text."
        )
    return chunk


def validate_structured_proposal(
    proposal: Mapping[str, Any], request: WorkerRequest
) -> Mapping[str, Any]:
    """Hold the schema and the citation rule the store also enforces.

    A named field must be one the type actually carries — a value under a field
    the schema does not state cannot be read back by any rule written against
    that schema, so it is a silent loss rather than an extra.
    """

    known = {
        str(field.get("name")): field
        for field in request.unit_input.get("schema_fields") or []
    }
    records = list(proposal.get("records") or [])
    if (
        not records
        and request.unit_input.get("schema_sampled_this_document")
        and request.unit_input.get("sole_chunk")
    ):
        # An empty records array is normally a complete answer: a page of prose
        # inside a transaction document states no record. Not here. This
        # document is one the type's schema was induced *from*, so a sample
        # read its fields off this very text, and this chunk is the whole
        # document — there is no other page the records could be on. Accepting
        # it stored three vouchers as analysed, structured, schema-stamped and
        # empty, which is the silent degradation this profile exists to remove.
        raise WorkerResponseValidationError(
            "records is empty, but this document's own fields are what the "
            f"'{request.unit_input.get('document_type')}' schema was induced "
            "from, and this chunk is the whole document. Extract the record it "
            "states; report only fields the chunk actually prints."
        )
    citations = {
        str(item.get("id"))
        for item in proposal.get("citations") or []
        if isinstance(item, Mapping)
    }
    for index, record in enumerate(records):
        for field in record.get("fields") or []:
            name = str(field.get("name"))
            definition = known.get(name)
            if definition is None:
                raise WorkerResponseValidationError(
                    f"records[{index}] names field '{name}', which this document "
                    "type does not carry. Report it under additional_fields."
                )
            if str(definition.get("cardinality") or "one") == "one" and field["entry"] != 1:
                raise WorkerResponseValidationError(
                    f"Field '{name}' appears once on this type, so entry must be 1."
                )
            if bool(definition.get("verbatim", True)) and not field.get("citation"):
                raise WorkerResponseValidationError(
                    f"Field '{name}' is stated on the record and needs a citation."
                )
            if field.get("citation") and field["citation"] not in citations:
                raise WorkerResponseValidationError(
                    f"Field '{name}' cites '{field['citation']}', which is not a "
                    "citation you declared."
                )
        for field in record.get("additional_fields") or []:
            if known.get(str(field.get("name"))) is not None:
                raise WorkerResponseValidationError(
                    f"'{field.get('name')}' is a field of this type; report it "
                    "under fields rather than additional_fields."
                )
            if not field.get("citation"):
                raise WorkerResponseValidationError(
                    f"Additional field '{field.get('name')}' needs a citation."
                )
    return proposal


def run_structured_worker(
    request: WorkerRequest,
    gateway: ModelGateway,
    attempt: WorkerAttempt,
) -> str:
    """Extract one chunk against its document type's frozen schema."""

    # The chunk itself, not just its identifiers. This worker is asked to
    # extract what the chunk states and to quote it character for character,
    # and it was being sent 68 bytes of ids: document, chunk, page. An empty
    # records array was then the only honest answer available to it, which is
    # exactly what five vouchers returned — and, before the contradiction check
    # above existed, what got stored as their completed structured analysis.
    chunk = _supplied_structured_chunk(request)
    payload = {
        "document_id": str(request.unit_input.get("document_id") or ""),
        "chunk_id": str(request.unit_input.get("chunk_id") or ""),
        "page": request.unit_input.get("page"),
    }
    user = (
        f"{json.dumps(payload, separators=(",", ":"), default=str)}\n\n"
        f"RAW SOURCE CHUNK:\n{chunk['text']}"
    )
    if attempt.is_repair:
        user += (
            "\n\nYour previous response could not be used: "
            + "; ".join(attempt.validation_errors)
            + ". Return a complete corrected JSON object."
        )
        if attempt.previous_response:
            user += "\n\nYOUR PREVIOUS RESPONSE:\n" + attempt.previous_response
    activity = dict(request.activity)
    activity.setdefault(
        "context_metrics",
        {
            "worker_kind": "document_analysis_structured",
            "total_characters": request.context.supplied_size.characters,
            "estimated_tokens": request.context.supplied_size.estimated_tokens,
            "selected_items": request.context.supplied_size.items,
        },
    )
    descriptor = str(request.unit_input.get("schema_descriptor") or "")
    field_names = [
        str(field.get("name"))
        for field in request.unit_input.get("schema_fields") or []
        if str(field.get("name") or "")
    ]
    tool = _structured_submission_tool(field_names)
    message = gateway.complete(
        _structured_system(descriptor),
        user,
        activity,
        attempt=attempt.number,
        tools=[tool],
        tool_choice={
            "type": "function",
            "function": {"name": STRUCTURED_SUBMISSION_TOOL},
        },
        return_message=True,
    )
    return submission_response(message, STRUCTURED_SUBMISSION_TOOL)


STRUCTURED_RESPONSE_SCHEMA = WorkerResponseSchema(
    schema_id="documents.analysis_structured.response",
    schema_hash=_sha256_text(
        "documents-structured-response:records-fields-additional-citations"
    ),
    validator=_structured_response_schema,
)
STRUCTURED_WORKER = WorkerDefinition(
    worker_id=STRUCTURED_WORKER_ID,
    # The schema is per-workspace, so it cannot be part of a module-level prompt
    # hash. What is hashed is the instruction text around it; the descriptor
    # travels on the unit input and is covered by the unit's own input hash,
    # which is what re-expands a unit when a re-derived schema changes it.
    prompt_hash=_sha256_text(_structured_system("<schema>")),
    response_schema=STRUCTURED_RESPONSE_SCHEMA,
    repair_policy=WorkerRepairPolicy(
        max_repair_attempts=1,
        guidance_hash=_sha256_text(
            "Repair the structured extraction against the document type's schema."
        ),
    ),
    implementation=run_structured_worker,
    semantic_validator=validate_structured_proposal,
)

WORKERS.register(STRUCTURED_WORKER)

# --------------------------------------------------------------------------- #
# whole-document evidence read
# --------------------------------------------------------------------------- #
READ_WORKER_ID = "documents.evidence_read"
DOCUMENT_READ_TEXT_SOURCE_ID = "document_pages"
DOCUMENT_READ_IMAGE_SOURCE_ID = "document_page_images"

READ_SUBMISSION_TOOL = "submit_document_reading"


def master_descriptor(
    document_type: str,
    fields: Iterable[Mapping[str, Any]],
    *,
    documents_read: int = 0,
) -> str:
    """Render a type's accumulating master as prompt text.

    The prior art a document is shown: what the documents of its type before it
    settled on, so it reuses those names rather than coining a synonym.
    ``approved_by_id`` and ``approved_by_employee_id`` cannot both enter a master
    that already holds one of them, and this text is where that is decided.

    Fill counts travel with it, and they are not a refinement. A single
    internally-produced confirmation genuinely contributes ``printed_by_name`` to
    its type — harmless as a hint, misleading as a selector — and an authoring
    turn shown names without frequencies read a 0-of-11 field as a comparison it
    could write. One of eighteen would have read exactly the same to it.
    """

    if not list(fields):
        return (
            f"DOCUMENT TYPE {document_type}\n"
            "No document of this type has been read yet, so it carries no fields "
            "and the records[].fields and document_fields arrays must stay empty. "
            "This document is the first: every fact it states is a new field. "
            "Report all of them under new_fields, each with a full descriptor — "
            "name, role, value_type, cardinality, scope, verbatim, confidence, "
            "label, reason — and a values array. Return one entry in records per "
            "record the document carries, each with an empty fields array; a "
            "record-scope field's values name the record each belongs to."
        )
    lines = [
        f"DOCUMENT TYPE {document_type}",
        f"Read so far: {documents_read} document{'s' if documents_read != 1 else ''}.",
        "Fields documents of this type have stated:",
    ]
    for field in fields:
        parts = [
            f"  {field.get('name')} — {field.get('value_type')}",
            f"role {field.get('role')}",
        ]
        fill = field.get("fill_count")
        if fill is not None:
            parts.append(f"stated by {fill} of {documents_read}")
        if str(field.get("scope") or "") == "document":
            parts.append("stated once for the whole document; report under document_fields")
        if str(field.get("cardinality") or "one") == "many":
            parts.append("may appear more than once")
        if not bool(field.get("verbatim", True)):
            parts.append("interpretive; needs no excerpt")
        lines.append("; ".join(parts))
    return "\n".join(lines)


def _read_system(descriptor: str) -> str:
    return f"""[agent:document_evidence_read]
Read this whole document and report every record it states.

You are given the document's text and, where a page carries no usable text, that
page as an image. A stamp, a signature block, or a countersigned approval is
routinely on a scanned page, and it is evidence like any other — read it.

Pages after the first may be attached supporting documents (such as an invoice,
receipt, purchase order, or approval sheet bundled behind a cover voucher).
Read every supplied page and report the values they state; do not stop after
the first page.

Report only what the document says. Do not infer a value from a filename, from
metadata, or from what a document of this type usually contains. A field the
document does not state is simply absent — never guess one to fill the
vocabulary.

{descriptor}

The fields listed above are what documents of this type have stated before.
They are prior art, not a record of this document: **report a value for every
one of them this document states**, under records[].fields. A field listed above
that this document does not print is simply absent — but silence about a field
the document does print is a false absence, and absence is what an audit reads
as the finding.

A record is one transaction the document evidences. A payment instruction, a
dealing ticket or a confirmation is one transaction, so one record. A bank
statement, a ledger extract, or an invoice listing several lines carries one
record per line: each dated line of a statement is its own record. Never fold
several lines into one record as lists of values — a record holding three dates
and two amounts cannot say which amount belongs to which date.

A document that carries several records usually also states facts about all of
them at once: a statement's account, currency and opening balance; an invoice's
number and supplier above its lines. Those go under document_fields, once. They
apply to every record, so do not repeat them on the records and do not make a
record of them — a record holding only the header is not a transaction.

records is an array. Each entry is one record the document carries, with:
  fields — the fields *listed above* that this record states, as
    {{"name": one of the names above, "entry": 1-based position when this one
      record states the field more than once (two signatories, the two legs of a
      swap) — never a line number, because separate lines are separate records,
      "value": the value exactly as printed,
      "citation": the id of a citation showing it}}

document_fields is an array of the fields *listed above* that the document
states once for all of its records, in the same shape as a record's fields.
Leave it empty when the document is a single transaction: its facts are that
one record's.

new_fields is for a fact this document states that no field above can hold. Each
entry both *declares* the field for the type and *fills* it wherever this
document states it:
  {{"name": lower_snake_case, "role", "value_type", "cardinality", "scope",
    "verbatim", "confidence", "label", "reason": why the type needs this field,
    "values": [{{"record": the 1-based index of the record in records this value
      belongs to — omit it for a document-scope field, "entry", "value",
      "citation"}}]}}

scope says where the field is stated:
  record   — a fact about one transaction. On a single-transaction document,
             every fact is record scope.
  document — a fact the document states once that is true of all of its
             records, such as a statement's account or currency.

Declare each field once, however many records state it, and list one entry in
its values array per record. A statement with twenty transaction lines is twenty
records: it declares its columns once with scope record and fills each of them
on twenty records, and declares its account once with scope document and one
value — declaring the same name twice is refused.

The document text keeps each page's layout. A table's columns stay aligned under
their headings, and a cell left blank is blank space: take a value's column from
where it sits under the headings, not from its order along the line. A statement
line that shows one amount and a balance has the amount under Debit or under
Credit, and which one it is decides the field it fills.

Add a field freely — a document stating something the vocabulary has no place
for is the common case, and it cannot invalidate an earlier reading. But do not
add a field that means what an existing one means under a different name. A
synonym is the one thing this vocabulary cannot absorb: two names for one fact
split every rule written against either of them.

Field names are lower_snake_case and describe the fact, not this instance:
invoice_number, not inv_1042.

role says what a new field is *for*, and is the only part with consequences:
  identifier — a reference that could tie this document to another one. A
               document number, an order number, a contract number. Its
               value_type must be identifier. Choosing this wrongly either
               invents a link or loses one, so state it deliberately.
  party      — a named person, company, or department.
  control    — evidence that someone performed a step: an approval, a signature,
               a checked box, an attachment reference.
  attribute  — anything else the document states.

value_type says how the value is read when one document is compared with
another, so type the value, not how it is printed:
  identifier — the value of an identifier field, and only that.
  date       — a calendar date.
  amount     — a sum of money: a price, a total, a fee, a balance, an amount
               billed or paid. "PKR 2,900,000.00", "2,900,000" under an amount
               heading and "$1,200" are all amounts.
  number     — any other quantity: a count, a quantity with its unit
               ("20 Laptops"), a rate, a percentage.
  boolean    — a yes-or-no fact, such as a checked box.
  text       — words: a description, a name, an address, a status.
A currency, a unit or a thousands separator around a figure never makes it
text. A figure typed as text is never compared as one.

verbatim is false only when the value does not appear in the document as text —
the *role* a named party plays, the *decision* a signature block represents.
Anything printed on the page is verbatim.

renames is for the rare case where a name above is *wrong* about what the field
holds, as {{"from": the name above, "to": lower_snake_case, "reason": one
sentence}}. Preferring your own phrasing is never grounds: every document has
some reason its wording reads better, and eighteen renames in a row is a
vocabulary that never settles. A rename re-opens every document of this type
already read, because they were read under the old name.

A field being renamed still reports its value under the name listed above — the
rename is applied afterwards.

Never remove a field, and never report a field above under a different meaning.

citations is an array of objects with id, page, and a short exact `excerpt`
copied verbatim from the document. Every excerpt must appear character for
character — do not join separate lines, tidy spacing, or paraphrase. Quote the
line carrying the fact and no more: at most {CITATION_EXCERPT_LINES} lines and
{CITATION_EXCERPT_CHARACTERS} characters. Each line of a table is cited by its
own excerpt, so each record cites the line it was read from. A value you read
from a page image cites that page, with the excerpt as you transcribed it.

Every value you report must carry a citation, except a field marked interpretive
above.

Return an empty records array when this document carries no record at all. A
transaction document stating no record is a truthful reading and must not be
made to invent one.

audit_notes records observations visible on the face of the document — a missing
signature or date, an unreferenced attachment, an internal inconsistency, an
alteration, an incomplete field. State the observation and why it matters. Do
not conclude that a control operated or failed. Return an empty array when there
is no such observation.

{JSON_RULES} {LANGUAGE_RULES}"""


def _read_descriptor_field(raw: object, label: str) -> dict[str, Any]:
    """Validate one declared descriptor, plus the value that introduces it.

    ``_schema_field`` is the validator the sample worker already used and is
    reused unchanged, because the vocabularies — ``FIELD_ROLES``,
    ``VALUE_TYPES``, ``CARDINALITIES`` — are the same ones the schema store
    enforces and a second definition of them would drift. What is added here is
    the half that makes a declaration cost something: a field enters the master
    only by being filled, so the descriptor arrives with the record it appears
    on, its value, and its citation.
    """

    if not isinstance(raw, Mapping):
        raise WorkerResponseValidationError(f"{label} must be an object.")
    descriptor = _schema_field(raw, label)
    supplied = raw.get("values")
    if not isinstance(supplied, (list, tuple)) or not supplied:
        raise WorkerResponseValidationError(
            f"{label} declares a field but states no value. A field enters the "
            "vocabulary only by being filled in the document that introduces it."
        )
    document_scope = descriptor.get("scope") == "document"
    values = []
    for position, item in enumerate(supplied):
        where = f"{label}.values[{position}]"
        if not isinstance(item, Mapping):
            raise WorkerResponseValidationError(f"{where} must be an object.")
        # A document-scope value belongs to every record, so it names none; a
        # record index sent with one anyway is ignored rather than refused.
        record = None if document_scope else item.get("record", 1)
        if not document_scope and (
            isinstance(record, bool) or not isinstance(record, int) or record < 1
        ):
            raise WorkerResponseValidationError(
                f"{where} needs the 1-based index of the record it appears on."
            )
        entry = item.get("entry", 1)
        if isinstance(entry, bool) or not isinstance(entry, int) or entry < 1:
            raise WorkerResponseValidationError(
                f"{where} needs a positive integer entry."
            )
        value = item.get("value")
        if value is None or str(value).strip() == "":
            raise WorkerResponseValidationError(f"{where} needs a value.")
        values.append(
            {
                "record": record,
                "entry": entry,
                "value": str(value),
                "citation": str(item.get("citation") or "").strip(),
            }
        )
    return {
        **descriptor,
        "reason": str(raw.get("reason") or "").strip(),
        "values": values,
    }


def _read_response_schema(response: str) -> Mapping[str, Any]:
    payload = decode_json_response(response)
    if not isinstance(payload, Mapping):
        raise WorkerResponseValidationError("The reading response must be an object.")
    raw_records = payload.get("records")
    if not isinstance(raw_records, list):
        raise WorkerResponseValidationError("The response must carry a records array.")
    records = []
    for index, raw in enumerate(raw_records):
        if not isinstance(raw, Mapping):
            raise WorkerResponseValidationError(f"records[{index}] must be an object.")
        records.append(
            {
                "fields": [
                    _structured_value(
                        item, f"records[{index}].fields[{position}]", extra=False
                    )
                    for position, item in enumerate(raw.get("fields") or [])
                ]
            }
        )
    raw_document_fields = payload.get("document_fields") or []
    if not isinstance(raw_document_fields, list):
        raise WorkerResponseValidationError("document_fields must be an array.")
    document_fields = [
        _structured_value(item, f"document_fields[{position}]", extra=False)
        for position, item in enumerate(raw_document_fields)
    ]
    new_fields = [
        _read_descriptor_field(item, f"new_fields[{position}]")
        for position, item in enumerate(payload.get("new_fields") or [])
    ]
    renames = []
    for position, raw in enumerate(payload.get("renames") or []):
        if not isinstance(raw, Mapping):
            raise WorkerResponseValidationError(
                f"renames[{position}] must be an object."
            )
        source = str(raw.get("from") or "").strip()
        target = str(raw.get("to") or "").strip()
        if not source or not target:
            raise WorkerResponseValidationError(
                f"renames[{position}] needs both 'from' and 'to'."
            )
        renames.append(
            {
                "from": source,
                "to": target,
                "reason": str(raw.get("reason") or "").strip(),
            }
        )
    return {
        "analysis_profile": "structured",
        "records": records,
        "document_fields": document_fields,
        "new_fields": new_fields,
        "renames": renames,
        "audit_notes": list(payload.get("audit_notes") or []),
        "citations": list(payload.get("citations") or []),
    }


def _read_submission_tool(
    record_names: Sequence[str], document_names: Sequence[str] | None = None
) -> dict[str, Any]:
    """The provider-enforced shape for one whole-document reading.

    ``record_names`` are what a record may state: the type's record-scope
    fields. ``document_names`` are what ``document_fields`` may carry, which is
    every field the type has — a record-scope fact a multi-line document states
    once for all its lines lands on every record either way, so offering it
    there costs nothing. The reverse is the one closed door: a document-scope
    field is never offered to a record, because a header fact on one line is
    exactly the reading that leaves the other lines without it. Omitted,
    ``document_names`` is ``record_names``.

    A merge of two shapes that already exist rather than new machinery:
    ``_structured_submission_tool`` constrains ``name`` to an enum of the type's
    fields, so naming a field the type does not carry stops being something the
    model can do; ``_schema_field`` validates a full field descriptor. Reading a
    document and learning what its type carries are now the same act, so the
    call needs both.

    There is no ``additional_fields``. It existed to hold a fact a frozen
    vocabulary had no room for, and under a master there is no such fact — the
    master takes the field. Keeping both channels open would be worse than
    having no master at all: one asks for a full descriptor and a reason, the
    other for a name and a value, and a model offered both reaches for the cheap
    one every time.

    The enum is fixed when the call is made, which is what makes it enforceable.
    A field being renamed in this same response therefore reports its value under
    the name the enum offers, and the commit applies the rename afterwards.
    """

    # A type nothing has been read into yet has no names to offer, and this is
    # the case that has to be closed *structurally* rather than by the validator.
    # Measured on the treasury corpus: with a free-string ``name`` here, seven of
    # eight first-of-type reads put their fields in ``records`` anyway and failed
    # validation — and because a type's first read is what fills its master, the
    # sibling behind it faced the same empty master and failed the same way. The
    # enum is what makes "name a field this type does not carry" impossible, so
    # where there is nothing to enumerate the array itself is closed: with
    # ``maxItems: 0`` the only place a value can go is ``new_fields``, which is
    # where a first document's values belong anyway.
    #
    # The alternative — letting an unknown name through and treating it as an
    # implicit new field — is ``additional_fields`` by another name: a name and a
    # value with no descriptor, no role, and no reason. The descriptor is the
    # point.
    all_names = list(
        dict.fromkeys(record_names if document_names is None else document_names)
    )

    def name_property(names: Sequence[str]) -> dict[str, Any]:
        return (
            {"type": "string", "enum": list(names)}
            if names
            else {"type": "string", "minLength": 1}
        )

    def stated_array(names: Sequence[str]) -> dict[str, Any]:
        stated = {
            "type": "object",
            "properties": {
                "name": name_property(names),
                "entry": {"type": "integer", "minimum": 1},
                "value": {"type": "string", "minLength": 1},
                # Required, and empty where the field is interpretive: demanding
                # a quote for a value the document never prints is unsatisfiable.
                "citation": {"type": "string"},
            },
            "required": ["name", "entry", "value", "citation"],
            "additionalProperties": False,
        }
        return (
            {"type": "array", "items": stated}
            if names
            else {"type": "array", "items": stated, "maxItems": 0}
        )

    filled = {
        "type": "object",
        "properties": {
            # Not required: a document-scope field's value belongs to every
            # record and names none.
            "record": {"type": "integer", "minimum": 1},
            "entry": {"type": "integer", "minimum": 1},
            "value": {"type": "string", "minLength": 1},
            "citation": {"type": "string", "minLength": 1},
        },
        "required": ["entry", "value", "citation"],
        "additionalProperties": False,
    }
    declared = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "minLength": 1},
            "role": {"type": "string", "enum": list(_FIELD_ROLES)},
            "value_type": {"type": "string", "enum": list(_VALUE_TYPES)},
            "cardinality": {"type": "string", "enum": ["one", "many"]},
            "scope": {"type": "string", "enum": list(_FIELD_SCOPES)},
            "verbatim": {"type": "boolean"},
            "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
            "label": {"type": "string"},
            "reason": {"type": "string"},
            # Declared once, filled on every record that states it. A nostro
            # statement carries one record per transaction line, and a field the
            # type does not carry yet cannot be named in the enum — so without
            # this a multi-record first document could fill only its first
            # record, and the model's only way out was to declare the same field
            # once per record, which the contract refuses.
            "values": {"type": "array", "items": filled, "minItems": 1},
        },
        "required": [
            "name",
            "role",
            "value_type",
            "cardinality",
            "scope",
            "verbatim",
            "confidence",
            "label",
            "reason",
            "values",
        ],
        "additionalProperties": False,
    }
    renamed = {
        "type": "object",
        "properties": {
            "from": name_property(all_names),
            "to": {"type": "string", "minLength": 1},
            "reason": {"type": "string", "minLength": 1},
        },
        "required": ["from", "to", "reason"],
        "additionalProperties": False,
    }
    return {
        "type": "function",
        "function": {
            "name": READ_SUBMISSION_TOOL,
            "description": (
                "Submit every record this document states — one per transaction, "
                "one per line of a statement — under the fields its type carries, "
                "with what the document states once for all its records under "
                "document_fields, declaring any field the type does not yet have. "
                "Submit an empty records array only when the document states no "
                "record at all."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "records": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {"fields": stated_array(record_names)},
                            "required": ["fields"],
                            "additionalProperties": False,
                        },
                    },
                    "document_fields": stated_array(all_names),
                    "new_fields": {"type": "array", "items": declared},
                    "renames": {"type": "array", "items": renamed},
                    "citations": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "id": {"type": "string", "minLength": 1},
                                "page": {"type": "integer", "minimum": 1},
                                "excerpt": {
                                    "type": "string",
                                    "minLength": 1,
                                    "maxLength": CITATION_EXCERPT_CHARACTERS,
                                },
                            },
                            "required": ["id", "page", "excerpt"],
                            "additionalProperties": False,
                        },
                    },
                    "audit_notes": {"type": "array", "items": {"type": "string"}},
                },
                "required": [
                    "records",
                    "document_fields",
                    "new_fields",
                    "renames",
                    "citations",
                    "audit_notes",
                ],
                "additionalProperties": False,
            },
        },
    }


def _supplied_document_text(request: WorkerRequest) -> Mapping[str, Any]:
    """The whole document's text, which the reading and its citations bind to.

    Raising when it is absent keeps the read's one bound a contract: a document
    that exceeded the window is reported as over-window by the unit generator
    before it gets here, and a read reaching the model with no text would
    produce an empty reading that looks exactly like a document stating nothing.
    """

    supplied = _resolved_item(request, DOCUMENT_READ_TEXT_SOURCE_ID)
    if not str(supplied.get("text") or ""):
        raise WorkerContractError("The supplied document carries no text to read.")
    return supplied


def validate_read_proposal(
    proposal: Mapping[str, Any], request: WorkerRequest
) -> Mapping[str, Any]:
    """Hold the master, the citation rule, and the modification asymmetry.

    The asymmetry is enforced by *cost*, not by judging the reason: whether a
    rename is a genuine correction or a preferred synonym is not a question code
    can settle, and a validator that tried would either wave everything through
    or refuse corrections that were right. So a rename is applied and recorded,
    and it re-opens every prior reading of the type on the same terms a
    late-added field does. What is refused here is only what is structurally
    incoherent.
    """

    # Cardinality is deliberately *not* enforced here, and the schema-guided
    # extraction it replaces did enforce it. Under a frozen schema an ``entry``
    # above one on a ``cardinality: one`` field was a model error, because the
    # schema was settled before the document was read. Under an accumulating
    # master it is evidence: the field's cardinality is a guess made from
    # whichever document introduced it, and a later document stating it twice
    # proves the type carries two. Refusing it charged document one's guess to
    # document two — measured, the second dealing ticket failed outright and
    # blocked its type's stamp. The master widens instead.
    known = {
        str(field.get("name")): field
        for field in request.unit_input.get("master_fields") or []
    }
    records = list(proposal.get("records") or [])
    document_fields = list(proposal.get("document_fields") or [])
    new_fields = list(proposal.get("new_fields") or [])
    renames = list(proposal.get("renames") or [])
    citations = {
        str(item.get("id"))
        for item in proposal.get("citations") or []
        if isinstance(item, Mapping)
    }

    stated_values = (
        sum(len(record.get("fields") or []) for record in records)
        + len(document_fields)
        + sum(len(field.get("values") or []) for field in new_fields)
    )
    if not stated_values and citations:
        # Self-contradictory, and the shape a validator can name with certainty.
        # Measured: an FX confirmation returned fifteen citations and not one
        # field value — it plainly read the document and then filled nothing.
        # "This document states no record" cannot be true of a reading that
        # quoted the document fifteen times, so this is refused whatever the
        # master holds, and the genuinely empty reading — no records, no
        # citations — stays the complete answer the plan protects.
        raise WorkerResponseValidationError(
            f"You returned {len(citations)} citation(s) and not one field value. "
            "Every fact you quoted belongs under a field: report the values under "
            "records[].fields where this type already carries the name, and under "
            "new_fields where it does not."
        )
    if not stated_values and not known:
        # An empty ``records`` array is normally a complete answer: an evidence
        # document that carries no transaction record is a truthful reading and
        # must not be made to invent one. Not here. This document is the first of
        # its type, so what it states *is* the type's entire vocabulary — an
        # empty reading leaves every sibling behind it reading against nothing,
        # and the type reaches its stamp with no fields at all. The read saw the
        # whole document, so there is no other page the records could be on.
        #
        # Measured: a counterparty confirmation came back with zero records, zero
        # fields and zero citations, and took its type and its sibling with it.
        # This is the same contradiction the sampled profile refused, asked of
        # the document that now carries the vocabulary rather than the one the
        # sample was drawn from.
        raise WorkerResponseValidationError(
            "This reading states nothing at all, and it is the first document of "
            f"'{request.unit_input.get('document_type')}' — what it states is "
            "the whole vocabulary its type will be read under. Report the fields "
            "this document prints under new_fields, each with a descriptor and "
            "the records that fill it."
        )

    for position, rename in enumerate(renames):
        source = str(rename.get("from"))
        if source not in known:
            raise WorkerResponseValidationError(
                f"renames[{position}] renames '{source}', which this document "
                "type does not carry. Only a field listed above can be renamed."
            )
        target = str(rename.get("to"))
        if target in known and target != source:
            raise WorkerResponseValidationError(
                f"renames[{position}] renames '{source}' to '{target}', which this "
                "type already carries. Two names for one fact is what the "
                "vocabulary exists to prevent."
            )

    def check_stated(field: Mapping[str, Any], where: str) -> None:
        name = str(field.get("name"))
        definition = known.get(name)
        if definition is None:
            raise WorkerResponseValidationError(
                f"{where} names field '{name}', which this document type does "
                "not carry yet. Declare it under new_fields with a full "
                "descriptor, or use one of the names listed."
            )
        if bool(definition.get("verbatim", True)) and not field.get("citation"):
            raise WorkerResponseValidationError(
                f"Field '{name}' is stated on the document and needs a citation."
            )
        if field.get("citation") and field["citation"] not in citations:
            raise WorkerResponseValidationError(
                f"Field '{name}' cites '{field['citation']}', which is not a "
                "citation you declared."
            )

    for index, record in enumerate(records):
        for field in record.get("fields") or []:
            check_stated(field, f"records[{index}]")
            name = str(field.get("name"))
            if str(known[name].get("scope") or "") == "document":
                # The enum already withholds these from a record; this is the
                # same rule for a provider that does not enforce it.
                raise WorkerResponseValidationError(
                    f"records[{index}] states '{name}', which this type states "
                    "once for the whole document. Report it under "
                    "document_fields, where it applies to every record."
                )
    for position, field in enumerate(document_fields):
        check_stated(field, f"document_fields[{position}]")
    on_document = {str(field.get("name")) for field in document_fields}
    on_records = {
        str(field.get("name"))
        for record in records
        for field in record.get("fields") or []
    }
    both = sorted(on_document & on_records)
    if both:
        raise WorkerResponseValidationError(
            f"'{both[0]}' is reported both under document_fields and on a record. "
            "A fact the document states once for all its records goes under "
            "document_fields only; a fact that differs line by line goes on each "
            "record only."
        )

    renamed_to = {str(item.get("to")) for item in renames}
    for position, field in enumerate(new_fields):
        name = str(field.get("name"))
        if name in known:
            raise WorkerResponseValidationError(
                f"new_fields[{position}] declares '{name}', which this type "
                "already carries. Report its value under fields instead."
            )
        if name in renamed_to:
            raise WorkerResponseValidationError(
                f"new_fields[{position}] declares '{name}', which a rename in this "
                "same response also produces. A split is a rename plus a "
                "different new name."
            )
        document_scope = str(field.get("scope") or "") == "document"
        if document_scope:
            on_document.add(name)
        for index, value in enumerate(field.get("values") or []):
            where = f"new_fields[{position}].values[{index}]"
            if not document_scope and int(value.get("record") or 1) > len(records):
                raise WorkerResponseValidationError(
                    f"{where} fills record {value.get('record')}, but you "
                    f"returned {len(records)} record(s). A field enters the "
                    "vocabulary only by being filled on a record you reported."
                )
            if bool(field.get("verbatim", True)) and not value.get("citation"):
                raise WorkerResponseValidationError(
                    f"{where} states '{name}' and needs a citation."
                )
            if value.get("citation") and value["citation"] not in citations:
                raise WorkerResponseValidationError(
                    f"{where} cites '{value['citation']}', which is not a "
                    "citation you declared."
                )

    _validate_new_field_types(new_fields)

    declared_names = [str(field.get("name")) for field in new_fields]
    if len(declared_names) != len(set(declared_names)):
        raise WorkerResponseValidationError(
            "new_fields declares one name twice. Declare a field once and list "
            "every record that states it under its own values array."
        )
    _validate_record_shape(records, new_fields, on_document, known)
    return proposal


# A figure as documents print one: an optional currency in front, a number, and
# an optional unit, currency or percent sign after it. Narrow on purpose — it
# has to tell "PKR 2,900,000.00" and "20 Laptops" from a postal code or an
# address line, so a bare integer qualifies only with something marking it as
# a figure (a currency, a separator, decimals, a unit).
_PRINTED_FIGURE = re.compile(
    r"^\s*(?P<pre>[A-Z]{3}|Rs\.?|[$€£¥₹])?\s*\(?-?\d[\d,]*(?:\.\d+)?\)?"
    r"\s*(?P<post>%|[A-Za-z][A-Za-z.]{0,19})?\s*$"
)


def _printed_figure(value: str) -> bool:
    """Whether a printed value is a figure dressed as text.

    The check behind a text field's refusal. A bare integer is not enough on
    its own — "44000" is as likely a code as a count — so something on the
    value has to mark it as a figure.
    """

    match = _PRINTED_FIGURE.match(value)
    if match is None:
        return False
    number = re.search(r"\d[\d,]*(?:\.\d+)?", value)
    marked = bool(match.group("pre") or match.group("post"))
    return marked or bool(number and ("," in number.group(0) or "." in number.group(0)))


def _validate_new_field_types(new_fields: Sequence[Mapping[str, Any]]) -> None:
    """Refuse a field declared ``text`` whose every value is a figure.

    A field's type is fixed by the document that declares it — later readings
    fill it and cannot retype it — so this is the one moment a mistyped figure
    can be caught. Procurement's voucher declared ``payment_amount`` as text
    from "PKR 2,900,000.00", and the amount paid was never compared with the
    amount invoiced.
    """

    for position, field in enumerate(new_fields):
        if str(field.get("value_type") or "") != "text":
            continue
        values = [str(value.get("value") or "") for value in field.get("values") or []]
        if values and all(_printed_figure(value) for value in values):
            raise WorkerResponseValidationError(
                f"new_fields[{position}] declares '{field.get('name')}' as text, "
                f"but every value it states is a figure ({values[0]!r}). Type the "
                "value, not how it is printed: a sum of money is amount, and any "
                "other quantity — a count, a quantity with its unit, a rate — is "
                "number. A figure typed as text is never compared as one."
            )


def _validate_record_shape(
    records: Sequence[Mapping[str, Any]],
    new_fields: Sequence[Mapping[str, Any]],
    on_document: Collection[str],
    known: Mapping[str, Mapping[str, Any]],
) -> None:
    """Refuse the three shapes that leave a multi-line document unreadable.

    Measured on nineteen identically laid-out nostro statements: one record per
    line came back in only twelve. Five folded the three lines into one record as
    parallel lists — three dates, three balances, two debits, one credit — where
    an ``entry`` counts values within a field, so a blank Debit cell shifts every
    later value and nothing can say which amount belongs to which date. Two made
    the statement's header a record of its own, which a population then counts
    as a transaction with no date and no amount.
    """

    # Each record's own values, by name. Document-level values are kept apart:
    # they are copied onto every record at commit and say nothing about whether
    # the records were split correctly.
    own: list[dict[str, int]] = [{} for _ in records]
    for index, record in enumerate(records):
        for field in record.get("fields") or []:
            name = str(field.get("name"))
            own[index][name] = own[index].get(name, 0) + 1
    value_types = {
        name: str(definition.get("value_type") or "")
        for name, definition in known.items()
    }
    for field in new_fields:
        name = str(field.get("name"))
        value_types[name] = str(field.get("value_type") or "")
        if str(field.get("scope") or "") == "document":
            continue
        for value in field.get("values") or []:
            index = int(value.get("record") or 1) - 1
            if 0 <= index < len(own):
                own[index][name] = own[index].get(name, 0) + 1

    if on_document and not records:
        raise WorkerResponseValidationError(
            "You reported document_fields and no record. document_fields are "
            "facts about the records a document carries, so there must be at "
            "least one: a single transaction is one record holding its own "
            "facts, and a statement is one record per line."
        )
    if len(records) > 1:
        for index, counts in enumerate(own):
            if not counts:
                raise WorkerResponseValidationError(
                    f"records[{index}] states nothing of its own. A document's "
                    "header is not a transaction: report what it states once "
                    "for every record under document_fields, and keep records "
                    "for the transactions themselves."
                )
    for index, counts in enumerate(own):
        repeated = {name: count for name, count in counts.items() if count > 1}
        dated = {
            name: count
            for name, count in repeated.items()
            if value_types.get(name) == "date"
        }
        amounts = {
            name: count
            for name, count in repeated.items()
            if value_types.get(name) in _NUMERIC_VALUE_TYPES
        }
        lengths = {*dated.values(), *amounts.values()}
        if dated and amounts and len(lengths) > 1:
            listed = ", ".join(
                f"{count} × {name}" for name, count in sorted({**dated, **amounts}.items())
            )
            raise WorkerResponseValidationError(
                f"records[{index}] lists {listed}. Values of different fields in "
                "one record cannot be paired, so this loses which amount belongs "
                "to which date. Report each dated line as its own record, with "
                "what the document states once for all of them under "
                "document_fields."
            )


def run_read_worker(
    request: WorkerRequest,
    gateway: ModelGateway,
    attempt: WorkerAttempt,
) -> str:
    """Read one whole evidence document against its type's accumulating master."""

    supplied = _supplied_document_text(request)
    # Optional by design. Most evidence is digital, and a document with no
    # visually-routed page supplies none — which is why this is not
    # ``_supplied_media``, whose contract is that prepared media must be there.
    handles = [
        dict(item)
        for item in (
            _plain_json(raw)
            for raw in _source_items(request, DOCUMENT_READ_IMAGE_SOURCE_ID)
        )
        if isinstance(item, Mapping)
    ]
    payload = {
        "document_id": str(request.unit_input.get("document_id") or ""),
        "document_type": str(request.unit_input.get("document_type") or ""),
        "pages": supplied.get("pages"),
        "scanned_pages": sorted({int(item.get("page") or 0) for item in handles}),
    }
    user = (
        f"{json.dumps(payload, separators=(",", ":"), default=str)}\n\n"
        f"DOCUMENT TEXT:\n{supplied['text']}"
    )
    if handles:
        user += (
            "\n\nThe pages listed under scanned_pages carry no usable text and "
            "are supplied as images. Read them too — a control signature is "
            "routinely the only thing on such a page."
        )
    if attempt.is_repair:
        user += (
            "\n\nYour previous response could not be used: "
            + "; ".join(attempt.validation_errors)
            + ". Return a complete corrected JSON object."
        )
        if attempt.previous_response:
            user += "\n\nYOUR PREVIOUS RESPONSE:\n" + attempt.previous_response
    activity = dict(request.activity)
    activity.setdefault(
        "context_metrics",
        {
            "worker_kind": "document_evidence_read",
            "total_characters": request.context.supplied_size.characters,
            "estimated_tokens": request.context.supplied_size.estimated_tokens,
            "selected_items": request.context.supplied_size.items,
        },
    )
    descriptor = str(request.unit_input.get("master_descriptor") or "")
    master_fields = [
        field
        for field in request.unit_input.get("master_fields") or []
        if str(field.get("name") or "")
    ]
    master_names = [str(field.get("name")) for field in master_fields]
    record_names = [
        str(field.get("name"))
        for field in master_fields
        if str(field.get("scope") or "") != "document"
    ]
    media_kwargs: dict[str, Any] = (
        {"media": tuple(handles), "required_capabilities": ("vision",)}
        if handles
        else {}
    )
    message = gateway.complete(
        _read_system(descriptor),
        user,
        activity,
        attempt=attempt.number,
        tools=[_read_submission_tool(record_names, master_names)],
        tool_choice={
            "type": "function",
            "function": {"name": READ_SUBMISSION_TOOL},
        },
        return_message=True,
        **media_kwargs,
    )
    return submission_response(message, READ_SUBMISSION_TOOL)


READ_RESPONSE_SCHEMA = WorkerResponseSchema(
    schema_id="documents.evidence_read.response",
    schema_hash=_sha256_text(
        "documents-evidence-read-response:"
        "records-document-fields-new-fields-renames-citations"
    ),
    validator=_read_response_schema,
)
READ_WORKER = WorkerDefinition(
    worker_id=READ_WORKER_ID,
    # The master is per-workspace and moves as the type is read, so it cannot be
    # part of a module-level prompt hash. What is hashed is the instruction text
    # around it; the descriptor travels on the unit input and is covered by the
    # unit's own input hash, which is what re-expands a read when the vocabulary
    # its siblings settled has moved.
    prompt_hash=_sha256_text(_read_system("<master>")),
    response_schema=READ_RESPONSE_SCHEMA,
    repair_policy=WorkerRepairPolicy(
        max_repair_attempts=workflow.READ_REPAIR_ATTEMPTS,
        guidance_hash=_sha256_text(
            "Repair the document reading against the type's accumulating master."
        ),
    ),
    implementation=run_read_worker,
    semantic_validator=validate_read_proposal,
)

WORKERS.register(READ_WORKER)


# --------------------------------------------------------------------------- #
# documents.requirement_mapping (Phase 5 / Stage I)
# --------------------------------------------------------------------------- #
REQUIREMENT_MAPPING_WORKER_ID = "documents.requirement_mapping"
DOCUMENT_REQUIREMENT_SOURCE_ID = "requirement"
DOCUMENT_RETRIEVAL_CANDIDATES_SOURCE_ID = "retrieval_candidates"
_REQUIREMENT_VERDICTS = ("covered", "partly_covered", "not_found")
_VERDICT_ALIASES = {
    "covered": "covered",
    "full": "covered",
    "fully_covered": "covered",
    "partly_covered": "partly_covered",
    "partly covered": "partly_covered",
    "partially_covered": "partly_covered",
    "partially covered": "partly_covered",
    "partial": "partly_covered",
    "not_found": "not_found",
    "not found": "not_found",
    "missing": "not_found",
    "uncovered": "not_found",
    "gap": "not_found",
}

REQUIREMENT_MAPPING_SYSTEM = (
    "[agent:document_requirement_mapping]\n"
    "You are an internal audit compliance specialist comparing ONE regulatory "
    "requirement against candidate excerpts retrieved from the entity's "
    "policy and procedure documents.\n\n"
    "Judge strictly from the supplied `retrieval_candidates`. Never assume "
    "coverage that is not stated in the supplied excerpts, and never invent "
    "candidate IDs.\n\n"
    "This is a reading of the documents' design: whether what they require "
    "answers what the regulation requires. Nothing done under them is in "
    "front of you, so never judge, ask for, or mention records, evidence, "
    "logs or proof that the requirement was carried out — no \"no records "
    "are supplied\", no \"retain dated records\". A gap is what the "
    "documents do not require. Write about the documents themselves, by "
    "name — \"the outsourcing policy requires…\", never \"the excerpts\" "
    "or \"the supplied text\".\n\n"
    "Return ONE JSON object with:\n"
    "- `verdict`: one of `\"covered\"`, `\"partly_covered\"`, or `\"not_found\"`.\n"
    "  * `covered`: the supplied target excerpts address the core obligation, "
    "key actor/responsibility, and any explicit frequency, threshold, or "
    "mandatory elements stated in the requirement.\n"
    "  * `partly_covered`: the target excerpts address the topic or part of "
    "the obligation, but omit specific mandatory elements, thresholds, "
    "timings, actors, or operational procedure steps.\n"
    "  * `not_found`: none of the supplied target excerpts address this "
    "requirement (or no candidate excerpts were retrieved).\n"
    "- `rationale`: concise 1-3 sentence explanation citing specific `T#` "
    "candidate IDs (for example `[T1]`) when covered or partly covered.\n"
    "- `gap`: concise statement of what is missing or only partly addressed "
    "when `verdict` is `partly_covered` or `not_found`; empty string `\"\"` "
    "when `verdict` is `covered`.\n"
    "- `cited_candidate_ids`: array of `T#` IDs from `retrieval_candidates` "
    "that directly support your judgment (must be non-empty when `verdict` "
    "is `covered` or `partly_covered`; empty array when `not_found`).\n"
    "- `target_coverage`: array with one object per supplied target document: "
    "`{\"document_id\": \"...\", \"status\": \"covered\"|\"partly_covered\"|\"not_found\", "
    "\"summary\": \"...\", \"cited_candidate_ids\": [\"T1\"]}`.\n\n"
    f"{JSON_RULES} {LANGUAGE_RULES}"
)


def _normalize_verdict(raw: object) -> str:
    cleaned = " ".join(str(raw or "").strip().lower().replace("-", "_").split())
    if cleaned in _VERDICT_ALIASES:
        return _VERDICT_ALIASES[cleaned]
    underscored = cleaned.replace(" ", "_")
    if underscored in _VERDICT_ALIASES:
        return _VERDICT_ALIASES[underscored]
    return ""


def _requirement_mapping_response_schema(response: object) -> dict[str, Any]:
    raw = (
        decode_json_response(response)
        if isinstance(response, str)
        else response
    )
    if not isinstance(raw, Mapping):
        raise WorkerResponseValidationError(
            "Requirement mapping proposal must be a JSON object."
        )
    verdict = _normalize_verdict(raw.get("verdict"))
    if verdict not in _REQUIREMENT_VERDICTS:
        raise WorkerResponseValidationError(
            "verdict must be one of 'covered', 'partly_covered', or 'not_found'."
        )
    rationale = str(raw.get("rationale") or "").strip()
    if not rationale:
        raise WorkerResponseValidationError("rationale must be a non-empty string.")
    gap = str(raw.get("gap") or "").strip()
    raw_cids = raw.get("cited_candidate_ids")
    if raw_cids is None:
        cited_ids: list[str] = []
    elif isinstance(raw_cids, (list, tuple)):
        cited_ids = [
            str(item).strip() for item in raw_cids if str(item or "").strip()
        ]
    else:
        raise WorkerResponseValidationError("cited_candidate_ids must be an array.")
    raw_cov = raw.get("target_coverage")
    if raw_cov is None:
        target_cov: list[dict[str, Any]] = []
    elif isinstance(raw_cov, (list, tuple)):
        target_cov = []
        for entry in raw_cov:
            if not isinstance(entry, Mapping):
                continue
            doc_id = str(entry.get("document_id") or "").strip()
            status = _normalize_verdict(entry.get("status"))
            if not doc_id or status not in _REQUIREMENT_VERDICTS:
                continue
            entry_cids = [
                str(cid).strip()
                for cid in (entry.get("cited_candidate_ids") or [])
                if str(cid or "").strip()
            ]
            target_cov.append(
                {
                    "document_id": doc_id,
                    "status": status,
                    "summary": str(entry.get("summary") or "").strip(),
                    "cited_candidate_ids": list(dict.fromkeys(entry_cids)),
                }
            )
    else:
        raise WorkerResponseValidationError("target_coverage must be an array.")
    return {
        "verdict": verdict,
        "rationale": rationale,
        "gap": "" if verdict == "covered" else gap,
        "cited_candidate_ids": list(dict.fromkeys(cited_ids)),
        "target_coverage": target_cov,
    }


def _requirement_mapping_bundle(
    request: WorkerRequest,
) -> tuple[Mapping[str, Any], list[Mapping[str, Any]]]:
    req_content = _resolved_item(request, DOCUMENT_REQUIREMENT_SOURCE_ID)
    cand_items = _source_items(request, DOCUMENT_RETRIEVAL_CANDIDATES_SOURCE_ID)
    candidates = [
        item for item in cand_items if isinstance(item, Mapping)
    ]
    return req_content, candidates


def run_requirement_mapping_worker(
    request: WorkerRequest,
    gateway: ModelGateway,
    attempt: WorkerAttempt,
) -> str:
    req_bundle, candidates = _requirement_mapping_bundle(request)
    payload = {
        "source_document": _plain_json(req_bundle.get("source_document") or {}),
        "target_documents": _plain_json(req_bundle.get("target_documents") or []),
        "requirement": _plain_json(req_bundle.get("requirement") or {}),
        "retrieval_candidates": _plain_json(candidates),
    }
    user = (
        "Compare the regulatory requirement below against the retrieved target "
        "document excerpts and return the JSON verdict.\n\n"
        + json.dumps(payload, ensure_ascii=False, indent=2)
    )
    if attempt.is_repair:
        user += (
            "\n\nPREVIOUS RESPONSE WAS REJECTED:\n"
            f"Errors: {json.dumps(list(attempt.validation_errors), ensure_ascii=False)}\n"
            "Return one corrected JSON object citing only valid `T#` candidate IDs "
            "from `retrieval_candidates`."
        )
    req_info = req_bundle.get("requirement") or {}
    source_doc = req_bundle.get("source_document") or {}
    return gateway.complete(
        REQUIREMENT_MAPPING_SYSTEM,
        user,
        {
            "purpose": "document_requirement_mapping",
            "document_id": str(source_doc.get("document_id") or ""),
            "requirement_key": str(req_info.get("requirement_key") or ""),
            "candidate_count": len(candidates),
        },
        attempt=attempt.number,
    )


def validate_requirement_mapping_proposal(
    proposal: Mapping[str, Any], request: WorkerRequest
) -> dict[str, Any]:
    req_bundle, candidates = _requirement_mapping_bundle(request)
    candidate_by_id: dict[str, Mapping[str, Any]] = {}
    candidate_ci: dict[str, str] = {}
    for cand in candidates:
        cid = str(cand.get("candidate_id") or "").strip()
        if cid:
            candidate_by_id[cid] = cand
            candidate_ci[cid.casefold()] = cid

    verdict = str(proposal.get("verdict") or "")
    rationale = str(proposal.get("rationale") or "").strip()
    gap = str(proposal.get("gap") or "").strip()

    raw_cids = list(proposal.get("cited_candidate_ids") or [])
    normalized_cids: list[str] = []
    unknown_cids: list[str] = []
    for raw_cid in raw_cids:
        canonical = candidate_ci.get(str(raw_cid or "").strip().casefold())
        if canonical:
            if canonical not in normalized_cids:
                normalized_cids.append(canonical)
        else:
            unknown_cids.append(str(raw_cid))

    if unknown_cids:
        raise WorkerResponseValidationError(
            "cited_candidate_ids named unknown candidate(s): "
            + ", ".join(unknown_cids)
            + ". Cite only supplied T# candidate IDs."
        )
    if verdict in {"covered", "partly_covered"} and not normalized_cids:
        if candidates:
            raise WorkerResponseValidationError(
                f"verdict '{verdict}' requires at least one cited_candidate_ids "
                "entry from retrieval_candidates."
            )
        raise WorkerResponseValidationError(
            f"verdict cannot be '{verdict}' when no retrieval_candidates were supplied; "
            "use 'not_found'."
        )
    if verdict == "not_found":
        normalized_cids = []
        if not gap:
            gap = rationale

    target_docs = [
        item
        for item in (req_bundle.get("target_documents") or [])
        if isinstance(item, Mapping) and str(item.get("document_id") or "").strip()
    ]
    valid_target_ids = {str(item["document_id"]) for item in target_docs}
    cov_by_doc: dict[str, dict[str, Any]] = {}
    for entry in proposal.get("target_coverage") or []:
        if not isinstance(entry, Mapping):
            continue
        doc_id = str(entry.get("document_id") or "").strip()
        if doc_id not in valid_target_ids:
            continue
        entry_cids: list[str] = []
        for raw_cid in entry.get("cited_candidate_ids") or []:
            canonical = candidate_ci.get(str(raw_cid or "").strip().casefold())
            if (
                canonical
                and str(candidate_by_id[canonical].get("document_id") or "") == doc_id
                and canonical not in entry_cids
            ):
                entry_cids.append(canonical)
        status = str(entry.get("status") or "not_found")
        if status in {"covered", "partly_covered"} and not entry_cids:
            status = "not_found"
        cov_by_doc[doc_id] = {
            "document_id": doc_id,
            "status": status,
            "summary": str(entry.get("summary") or "").strip(),
            "cited_candidate_ids": entry_cids,
        }
    # Ensure every target document has an explicit coverage entry.
    for item in target_docs:
        doc_id = str(item["document_id"])
        if doc_id not in cov_by_doc:
            doc_cids = [
                cid
                for cid in normalized_cids
                if str(candidate_by_id[cid].get("document_id") or "") == doc_id
            ]
            cov_by_doc[doc_id] = {
                "document_id": doc_id,
                "status": verdict if doc_cids else "not_found",
                "summary": "",
                "cited_candidate_ids": doc_cids,
            }
    # Fold any valid per-target cited IDs into top-level cited_candidate_ids.
    for entry in cov_by_doc.values():
        for cid in entry["cited_candidate_ids"]:
            if cid not in normalized_cids:
                normalized_cids.append(cid)

    req_info = req_bundle.get("requirement") or {}
    return {
        "requirement_key": str(req_info.get("requirement_key") or ""),
        "verdict": verdict,
        "rationale": rationale,
        "gap": "" if verdict == "covered" else gap,
        "cited_candidate_ids": normalized_cids,
        "target_coverage": [
            cov_by_doc[str(item["document_id"])] for item in target_docs
        ],
        "candidates_considered": len(candidates),
    }


REQUIREMENT_MAPPING_RESPONSE_SCHEMA = WorkerResponseSchema(
    schema_id="documents.requirement_mapping.response",
    schema_hash=_sha256_text("v1:requirement-mapping-verdict"),
    validator=_requirement_mapping_response_schema,
)
REQUIREMENT_MAPPING_WORKER = WorkerDefinition(
    worker_id=REQUIREMENT_MAPPING_WORKER_ID,
    prompt_hash=_sha256_text(REQUIREMENT_MAPPING_SYSTEM),
    response_schema=REQUIREMENT_MAPPING_RESPONSE_SCHEMA,
    repair_policy=WorkerRepairPolicy(
        max_repair_attempts=1,
        guidance_hash=_sha256_text(
            "Repair the requirement mapping verdict using only supplied T# candidate IDs."
        ),
    ),
    implementation=run_requirement_mapping_worker,
    semantic_validator=validate_requirement_mapping_proposal,
)

WORKERS.register(REQUIREMENT_MAPPING_WORKER)


SEGMENT_WORKER_ID = "documents.segment_pack"
DOCUMENT_SEGMENTATION_SOURCE_ID = "document_segmentation"

SEGMENT_SYSTEM = f"""[agent:document_pack_segmentation]
You are inspecting the opening lines of every page in a multi-page evidence
file to decide whether it is one document or a pack of separate vouchers
(for example, a payment voucher followed by a vendor invoice, a goods receipt
note, and a purchase order).

Return one JSON object:
  {{"parts": [{{"start_page": 1, "end_page": 1, "title": "Payment Voucher"}}, ...]}}

Rules:
- Every page from 1 through the last page must belong to exactly one part, in
  ascending order, with no gaps and no overlaps.
- Keep continuation pages of the same voucher together in one part.
- Split whenever a new standalone voucher or supporting document begins on a
  page.
- If the whole file is one voucher, return a single part covering all pages.
{JSON_RULES}"""


def _segment_response_schema(response: str) -> dict:
    raw = decode_json_response(response)
    if not isinstance(raw, Mapping):
        raise WorkerResponseValidationError("Segmentation response must be a JSON object.")
    parts = raw.get("parts")
    if not isinstance(parts, (list, tuple)) or not parts:
        raise WorkerResponseValidationError("Segmentation response must include a non-empty 'parts' list.")
    normalized = []
    for index, item in enumerate(parts):
        if not isinstance(item, Mapping):
            raise WorkerResponseValidationError(f"parts[{index}] must be an object.")
        try:
            start_page = int(item.get("start_page") or 0)
            end_page = int(item.get("end_page") or 0)
        except (TypeError, ValueError) as error:
            raise WorkerResponseValidationError(
                f"parts[{index}] requires integer start_page and end_page."
            ) from error
        if start_page < 1 or end_page < start_page:
            raise WorkerResponseValidationError(
                f"parts[{index}] has invalid page range {start_page}..{end_page}."
            )
        normalized.append(
            {
                "start_page": start_page,
                "end_page": end_page,
                "title": str(item.get("title") or "").strip(),
            }
        )
    return {"parts": normalized}


def validate_segment_proposal(
    proposal: Mapping[str, Any], request: WorkerRequest
) -> dict:
    payload = _resolved_item(request, DOCUMENT_SEGMENTATION_SOURCE_ID)
    raw_pages = [
        int(item.get("page") or 0)
        for item in payload.get("pages") or []
        if isinstance(item, Mapping) and int(item.get("page") or 0) >= 1
    ]
    ordered = sorted(set(raw_pages))
    if not ordered:
        raise WorkerResponseValidationError("Segmentation context supplied no pages.")
    parts = list(proposal.get("parts") or [])
    if not parts:
        raise WorkerResponseValidationError("Segmentation proposal must list at least one part.")
    normalized_parts = []
    covered: list[int] = []
    for index, raw in enumerate(parts):
        start_page = int(raw.get("start_page") or 0)
        end_page = int(raw.get("end_page") or 0)
        part_pages = [p for p in ordered if start_page <= p <= end_page]
        if not part_pages:
            raise WorkerResponseValidationError(f"parts[{index}] covers no valid document pages.")
        normalized_parts.append(
            {
                "start_page": part_pages[0],
                "end_page": part_pages[-1],
                "pages": part_pages,
                "title": str(raw.get("title") or "").strip(),
            }
        )
        covered.extend(part_pages)
    if len(covered) != len(set(covered)):
        raise WorkerResponseValidationError("Segmentation parts cannot overlap pages.")
    if sorted(covered) != ordered:
        raise WorkerResponseValidationError(
            f"Segmentation parts must cover every page ({ordered[0]}..{ordered[-1]}) with no gaps."
        )
    normalized_parts.sort(key=lambda item: item["pages"][0])
    return {
        "document_id": str(payload.get("document_id") or request.unit_input.get("document_id") or ""),
        "parts": normalized_parts,
        "method": "model",
    }


def run_segment_worker(
    request: WorkerRequest,
    gateway: ModelGateway,
    attempt: WorkerAttempt,
) -> str:
    payload = _resolved_item(request, DOCUMENT_SEGMENTATION_SOURCE_ID)
    pages = list(payload.get("pages") or [])
    lines: list[str] = [
        f"Document has {len(pages)} pages. Opening lines per page:",
        "",
    ]
    for entry in pages:
        page_no = int(entry.get("page") or 0)
        openings = [str(item) for item in entry.get("opening_lines") or []]
        if entry.get("blank") or not openings:
            lines.append(f"Page {page_no}: [blank]")
        else:
            lines.append(f"Page {page_no}:")
            for text_line in openings:
                lines.append(f"  {text_line}")
    user = "\n".join(lines)
    if attempt.is_repair:
        errors_text = "; ".join(str(e) for e in attempt.validation_errors)
        user += (
            f"\n\nYour previous response could not be used: {errors_text}. "
            "Return contiguous non-overlapping page ranges covering every page."
        )
    activity = dict(request.activity)
    activity.setdefault(
        "context_metrics",
        {
            "worker_kind": "document_pack_segmentation",
            "total_characters": request.context.supplied_size.characters,
            "estimated_tokens": request.context.supplied_size.estimated_tokens,
            "selected_items": request.context.supplied_size.items,
        },
    )
    return gateway.complete(SEGMENT_SYSTEM, user, activity, attempt=attempt.number)


SEGMENT_RESPONSE_SCHEMA = WorkerResponseSchema(
    schema_id="documents.segment_pack.response",
    schema_hash=_sha256_text("v1:document-pack-segmentation"),
    validator=_segment_response_schema,
)
SEGMENT_WORKER = WorkerDefinition(
    worker_id=SEGMENT_WORKER_ID,
    prompt_hash=_sha256_text(SEGMENT_SYSTEM),
    response_schema=SEGMENT_RESPONSE_SCHEMA,
    repair_policy=WorkerRepairPolicy(
        max_repair_attempts=1,
        guidance_hash=_sha256_text(
            "Return contiguous non-overlapping page ranges covering every page."
        ),
    ),
    implementation=run_segment_worker,
    semantic_validator=validate_segment_proposal,
)

WORKERS.register(SEGMENT_WORKER)


__all__ = [
    "CHUNK_ANALYSES_SOURCE_ID",
    "CHUNK_RESPONSE_SCHEMA",
    "CHUNK_SYSTEM",
    "CHUNK_WORKER",
    "CHUNK_WORKER_ID",
    "DOCUMENT_CHUNK_SOURCE_ID",
    "DOCUMENT_METADATA_SOURCE_ID",
    "DOCUMENT_OUTLINE_SOURCE_ID",
    "DOCUMENT_READ_IMAGE_SOURCE_ID",
    "DOCUMENT_READ_TEXT_SOURCE_ID",
    "DOCUMENT_REQUIREMENT_SOURCE_ID",
    "DOCUMENT_RETRIEVAL_CANDIDATES_SOURCE_ID",
    "DOCUMENT_VISUAL_SOURCE_ID",
    "GROUP_MERGE_RESPONSE_SCHEMA",
    "GROUP_MERGE_SYSTEM",
    "GROUP_MERGE_WORKER",
    "GROUP_MERGE_WORKER_ID",
    "READ_RESPONSE_SCHEMA",
    "READ_SUBMISSION_TOOL",
    "READ_WORKER",
    "READ_WORKER_ID",
    "REDUCTION_RESPONSE_SCHEMA",
    "REDUCTION_SYSTEM",
    "REDUCTION_WORKER",
    "REDUCTION_WORKER_ID",
    "REQUIREMENT_MAPPING_RESPONSE_SCHEMA",
    "REQUIREMENT_MAPPING_SYSTEM",
    "REQUIREMENT_MAPPING_WORKER",
    "REQUIREMENT_MAPPING_WORKER_ID",
    "SEGMENT_RESPONSE_SCHEMA",
    "SEGMENT_SYSTEM",
    "SEGMENT_WORKER",
    "SEGMENT_WORKER_ID",
    "TRANSCRIBE_RESPONSE_SCHEMA",
    "TRANSCRIBE_SYSTEM",
    "TRANSCRIBE_WORKER",
    "TRANSCRIBE_WORKER_ID",
    "VISUAL_RESPONSE_SCHEMA",
    "VISUAL_SYSTEM",
    "VISUAL_WORKER",
    "VISUAL_WORKER_ID",
    "document_metadata",
    "master_descriptor",
    "reprefix_section_note",
    "run_chunk_worker",
    "run_read_worker",
    "run_category_worker",
    "run_classification_worker",
    "run_structured_worker",
    "run_reduction_worker",
    "run_requirement_mapping_worker",
    "run_visual_worker",
    "validate_chunk_proposal",
    "validate_read_proposal",
    "validate_classification_proposal",
    "validate_structured_proposal",
    "validate_reduction_proposal",
    "validate_requirement_mapping_proposal",
    "validate_visual_proposal",
]
