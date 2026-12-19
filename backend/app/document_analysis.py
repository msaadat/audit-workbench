"""Persistent, revisioned document analysis sidecars and status catalog."""

from __future__ import annotations

import hashlib
import json
import re
import threading
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from . import embedding
from .workspaces import AUDIT_PLAN_WORKSPACE_KIND, Workspace, WorkspaceError, write_json_atomic
from .text import non_latin_letter_ratio, plural_word

#: A generated narrative that has drifted into another script scores near 1.0;
#: English prose naming a Chinese counterparty or quoting a hanzi document title
#: scores a few percent. The gap between those is wide, so the threshold sits
#: well clear of legitimate borrowing without admitting a translated summary.
NARRATIVE_NON_LATIN_LIMIT = 0.20

ANALYSIS_SCHEMA_VERSION = "5"
ANALYSIS_PROMPT_VERSION = "document-analysis-v9-english-narrative-guard"
AUDIT_ENGAGEMENT = "audit_engagement"
ANNUAL_PLANNING = "annual_planning"
PLAN_PROMPT_VERSION = "annual_planning:v1"
STATUS_SCHEMA_VERSION = 1
ANALYSIS_CHUNK_CHARACTERS = 24_000
SECTION_NOTE_SCHEMA_VERSION = 1
SECTION_NOTE_INDEX_VERSION = 1
SECTION_NOTE_SOFT_CHARACTER_TARGET = 12_000
_SECTION_NOTE_SHA_RE = re.compile(r"^[0-9a-f]{12,64}$")


def reading_profile(workspace: Workspace) -> str:
    """The analytical perspective is independent of standard vs structured capture."""
    return ANNUAL_PLANNING if workspace.kind == AUDIT_PLAN_WORKSPACE_KIND else AUDIT_ENGAGEMENT


def prompt_version(workspace: Workspace) -> str:
    if reading_profile(workspace) == ANNUAL_PLANNING:
        return PLAN_PROMPT_VERSION
    return ANALYSIS_PROMPT_VERSION


def compatible_reading(workspace: Workspace, record: dict) -> bool:
    profile = reading_profile(workspace)
    if record.get("reading_profile", AUDIT_ENGAGEMENT) != profile:
        return False
    return profile == AUDIT_ENGAGEMENT or (
        record.get("reading_profile_version") == prompt_version(workspace)
        and bool(record.get("planning_reading"))
    )


def _markdown_text(value: object) -> str:
    text = " ".join(str(value if value is not None else "").split())
    for token in ("\\", "`", "*", "_", "[", "]", "<", ">"):
        text = text.replace(token, f"\\{token}")
    return text or "Not stated"


def _evidence_markers(value: object) -> str:
    supplied = value if isinstance(value, list) else [value]
    identifiers: list[str] = []
    for raw in supplied:
        identifier = (
            str(raw.get("id") or "") if isinstance(raw, Mapping) else str(raw or "")
        )
        if identifier and identifier not in identifiers:
            identifiers.append(identifier)
    return " ".join(f"[{identifier}]" for identifier in identifiers)


def _evidence_value(envelope: Mapping[str, object]) -> str:
    raw = envelope.get("raw_value")
    if raw in (None, ""):
        raw = envelope.get("value")
    text = _markdown_text(raw)
    if envelope.get("normalization_status") == "invalid":
        text += " *(invalid source value)*"
    markers = _evidence_markers(envelope.get("citation"))
    return f"{text} {markers}".rstrip()


def render_structured_summary(
    records: list[dict],
    document_type: str = "",
    *,
    document_fields: list[dict] | None = None,
) -> str:
    """Render schema-extracted records as the analysis summary, locally.

    Derived rather than generated: the facts are already exact and typed, so a
    model turn here would only paraphrase them and could introduce a value the
    record never stated.

    ``document_fields`` is what a multi-line document states once for all its
    records, such as a statement's account. It is shown once, ahead of the
    records, which are then passed with only their own fields.
    """

    if not records:
        return "## Structured evidence\n\nThis document states no record."
    lines = ["## Structured evidence"]
    if document_type:
        lines.append("")
        lines.append(f"Read as **{document_type}**.")
    if document_fields:
        lines.append("")
        lines.append("### Document")
        for field in document_fields:
            lines.append(f"- **{field.get('name')}**: {field.get('value')}")
    for position, record in enumerate(records, start=1):
        lines.append("")
        lines.append(f"### Record {position}")
        for field in record.get("fields") or []:
            lines.append(f"- **{field.get('name')}**: {field.get('value')}")
        for field in record.get("additional_fields") or []:
            lines.append(
                f"- *{field.get('name')}*: {field.get('value')} "
                "(outside the schema)"
            )
    return "\n".join(lines)


def render_structured_audit_notes(analyses: list[dict]) -> str:
    """Consolidate the audit notes each structured chunk reported."""

    notes = [
        str(note).strip()
        for item in analyses
        for note in item.get("audit_notes") or []
        if str(note).strip()
    ]
    if not notes:
        return (
            "## Audit notes\n\nNothing on the face of this document was "
            "reported as irregular."
        )
    return "## Audit notes\n\n" + "\n".join(f"- {note}" for note in notes)


def structured_summary(artifact: Mapping[str, object] | None) -> bool:
    """Whether this artifact's summary is a projection, not authored text.

    A projection has no auditor-authored override channel: the facts are
    already exact, so editing the rendering would put words on the record that
    the extraction does not support.
    """

    return bool(
        artifact
        and artifact.get("analysis_profile") == "structured"
        and artifact.get("summary_origin") == "structured_evidence"
    )


class AnalysisConflict(WorkspaceError):
    """A revision-checked analysis mutation used stale client state."""

_locks: dict[str, threading.RLock] = {}
_locks_guard = threading.Lock()
_catalog_lock = threading.RLock()


def document_lock(workspace: Workspace, document_id: str) -> threading.RLock:
    key = f"{workspace.root.resolve()}:{document_id}"
    with _locks_guard:
        return _locks.setdefault(key, threading.RLock())


def _root(workspace: Workspace, document_id: str) -> Path:
    return workspace.root / "Documents" / ".analysis" / document_id


def _index_path(workspace: Workspace, document_id: str) -> Path:
    return _root(workspace, document_id) / "index.json"


def _review_path(workspace: Workspace, document_id: str) -> Path:
    return _root(workspace, document_id) / "review.json"


def _generated_path(workspace: Workspace, document_id: str, analysis_id: str) -> Path:
    return _root(workspace, document_id) / "generated" / f"{analysis_id}.json"


def status_path(workspace: Workspace) -> Path:
    return workspace.root / "Documents" / ".status.json"


def default_status() -> dict:
    return {
        "analysis_run_state": "idle", "analysis_coverage_state": "none",
        "analysis_validity_state": None, "analysis_updated_at": None,
        "analysis_review_state": "not_applicable", "has_analysis_overrides": False,
        "candidate_analysis_id": None, "analysis_resumable_run_id": None,
        "search_index_state": "pending",
        "analysis_vision_used": False,
    }


def _read_json(path: Path, default: dict) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else dict(default)
    except (OSError, json.JSONDecodeError):
        return dict(default)


def _empty_index(document_id: str) -> dict:
    return {"schema_version": 1, "document_id": document_id, "revision": 0,
            "active_analysis_id": None, "candidate_analysis_id": None,
            "run_state": "idle", "resumable_run_id": None, "updated_at": None}


def _empty_review(document_id: str) -> dict:
    return {"schema_version": 1, "document_id": document_id, "revision": 0,
            "summary_override": None, "audit_notes_override": None,
            "review_state": "not_applicable", "reviewed_at": None,
            "updated_at": None, "decisions": []}


def load_index(workspace: Workspace, document_id: str) -> dict:
    return _read_json(_index_path(workspace, document_id), _empty_index(document_id))


def load_review(workspace: Workspace, document_id: str) -> dict:
    return _read_json(_review_path(workspace, document_id), _empty_review(document_id))


def extracted_text_sha(extracted: dict) -> str:
    existing = str(extracted.get("extracted_text_sha1") or "")
    if existing:
        return existing
    digest = hashlib.sha1()
    for page in extracted.get("pages") or []:
        digest.update(f"\n\fPAGE:{int(page.get('page') or 0)}\n".encode())
        digest.update(str(page.get("text") or "").encode("utf-8"))
    return digest.hexdigest()


def cache_identity(source_sha1: str, text_sha1: str,
                   schema_version: str = ANALYSIS_SCHEMA_VERSION,
                   prompt_version: str = ANALYSIS_PROMPT_VERSION,
                   prepared_media_set_hash: str = "") -> str:
    return hashlib.sha1(
        "\0".join(
            (
                source_sha1,
                text_sha1,
                schema_version,
                prompt_version,
                prepared_media_set_hash,
            )
        ).encode()
    ).hexdigest()


def _load_generated(workspace: Workspace, document_id: str, analysis_id: str | None) -> dict | None:
    if not analysis_id:
        return None
    value = _read_json(_generated_path(workspace, document_id, analysis_id), {})
    return value or None


def analysis_content_sha1(payload: dict) -> str:
    """Stable identity of one generated analysis' human-facing content.

    Covers exactly the fields a reduction produces, so a workflow reconciler can
    prove that the artifact on disk is the one its accepted proposal describes
    without comparing volatile identifiers or timestamps.
    """
    abstract = str(payload.get("abstract_markdown") or "").strip()
    material = {
        **({
            "planning_reading": payload["planning_reading"],
            "reading_profile_version": payload["reading_profile_version"],
        } if payload.get("planning_reading") else {}),
        **({"abstract_markdown": abstract} if abstract else {}),
        "summary_markdown": str(payload.get("summary_markdown") or "").strip(),
        "summary_origin": str(payload.get("summary_origin") or "model"),
        "audit_notes_markdown": str(payload.get("audit_notes_markdown") or "").strip(),
        "derived_text_markdown": str(
            payload.get("derived_text_markdown") or ""
        ).strip(),
        "derived_text_sha256": str(
            payload.get("derived_text_sha256")
            or hashlib.sha256(
                str(payload.get("derived_text_markdown") or "")
                .strip()
                .encode("utf-8")
            ).hexdigest()
        ),
        "citations": [
            dict(item) for item in payload.get("citations") or []
        ],
        # The generic field surface used by simple vouching, and the records a
        # schema-guided extraction states. Both content-addressed.
        "fields": dict(payload.get("fields") or {}),
        "records": list(payload.get("records") or []),
        "prepared_media_set_hash": str(
            payload.get("prepared_media_set_hash") or ""
        ),
        "coverage": dict(payload.get("coverage") or {}),
    }
    return hashlib.sha1(
        json.dumps(material, sort_keys=True, separators=(",", ":"), default=str).encode(
            "utf-8"
        )
    ).hexdigest()


def derived_text_index_sha(analysis: Mapping[str, object] | None) -> str:
    """Hash of the text an analysis contributes to local search, if any.

    A narrative summary or audit note is not indexed as search text; only a
    vision transcript (``derived_text_markdown``) adds searchable text. Keying
    the search identity to this value keeps an ordinary text analysis from
    marking every already-built search index stale.
    """
    derived = str((analysis or {}).get("derived_text_markdown") or "").strip()
    return hashlib.sha1(derived.encode("utf-8")).hexdigest() if derived else ""


def generated_record(workspace: Workspace, document_id: str) -> dict | None:
    """The newest durable generated analysis for a document, if one exists.

    A candidate supersedes the active artifact because it is what the most recent
    generation produced; the auditor decides whether it replaces the active one.
    """
    index = load_index(workspace, document_id)
    for key in ("candidate_analysis_id", "active_analysis_id"):
        artifact = _load_generated(workspace, document_id, index.get(key))
        if artifact:
            return artifact
    return None


# Audit notes are authored as a Markdown bullet list under one heading, one
# bullet per observation, each shaped "<statement>. <why it matters>; <what to
# obtain>. [C1]". A document with nothing to report says so in a plain
# paragraph and therefore yields no bullets at all.
_NOTE_BULLET = re.compile(r"^\s*[-*]\s+(?P<text>\S.*)$")
_CITATION_MARKER = re.compile(r"\s*\[[A-Za-z0-9][A-Za-z0-9-]*\]")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
# Some analyses lead a bullet with a bold summary of the observation, which is
# a better label than the first sentence of the prose that follows it.
_BOLD_LEAD = re.compile(r"^\*\*\s*(?P<lead>.+?)\s*\*\*\s*")
# Observations are read into a plain-text label and detail, so the emphasis
# markers around them render as literal asterisks rather than as emphasis.
_EMPHASIS = re.compile(r"\*\*|__|(?<![A-Za-z0-9])[*_`]|[*_`](?![A-Za-z0-9])")


def _plain(value: str) -> str:
    return " ".join(_EMPHASIS.sub("", str(value or "")).split()).strip()


def effective_audit_notes(workspace: Workspace, document_id: str) -> str:
    """The audit notes as they stand, auditor edits included.

    An override is what the auditor is prepared to stand behind, so it
    outranks the generated text wherever one exists.
    """
    override = load_review(workspace, document_id).get("audit_notes_override")
    if override is not None:
        return str(override)
    return str((generated_record(workspace, document_id) or {}).get(
        "audit_notes_markdown"
    ) or "")


def audit_observations(workspace: Workspace, document_id: str) -> list[dict]:
    """One record per observation the analysis recorded against a document.

    A projection of text that already exists, split where the notes are
    already split, so nothing here asserts anything the analysis did not. The
    leading sentence becomes the label a reader scans and the remainder — why
    it matters and what to obtain — becomes the detail underneath it.
    """
    observations: list[dict] = []
    for line in effective_audit_notes(workspace, document_id).splitlines():
        match = _NOTE_BULLET.match(line)
        if match is None:
            continue
        # Citation ids anchor the note to a page; they read as noise in a
        # one-line label, and the detail keeps them.
        body = _CITATION_MARKER.sub("", " ".join(match.group("text").split())).strip()
        statement, detail = split_note(body)
        if not statement:
            continue
        observations.append({
            "document_id": document_id,
            "statement": statement,
            "detail": detail,
        })
    return observations


def split_note(text: str) -> tuple[str, str]:
    """A note's leading statement and the reason under it.

    The shape every milestone highlight is built in: a line a reader scans and
    the why underneath it. Shared rather than reimplemented so a planning matter
    and a document observation cannot drift into looking like different kinds of
    thing. A bolded lead is the author saying which half is the statement; a
    plain note is split at its first sentence.
    """
    body = " ".join(str(text or "").split())
    lead = _BOLD_LEAD.match(body)
    if lead:
        return _plain(lead.group("lead")), _plain(body[lead.end():])
    parts = _SENTENCE_END.split(body, maxsplit=1)
    return _plain(parts[0]), _plain(parts[1] if len(parts) > 1 else "")


# The generated-analysis fields that identify the outcome. Provider, model, and
# generation timestamps are excluded so a parent/postcondition projection stays
# material rather than volatile.
_GENERATED_PROJECTION_FIELDS = (
    "id",
    "document_id",
    "source_sha1",
    "extracted_text_sha1",
    "derived_text_sha256",
    "prepared_media_set_hash",
    "cache_identity",
    "content_sha1",
    "agent_run_id",
    "summary_markdown",
    "summary_origin",
    "audit_notes_markdown",
    "derived_text_markdown",
    "vision_used",
    "generation_profiles",
    "citations",
    "coverage",
    "analysis_profile",
    "fields",
    "records",
)


def generated_projection(workspace: Workspace, document_id: str) -> dict | None:
    """Material projection of a document's generated analysis for hashing."""

    artifact = generated_record(workspace, document_id)
    if artifact is None:
        return None
    return {key: artifact.get(key) for key in _GENERATED_PROJECTION_FIELDS}


def effective_analysis_projection(workspace: Workspace, document_id: str) -> dict | None:
    """Material projection of the *active* reading and its effective auditor overrides.

    Unlike :func:`generated_projection`, this reads ``active_analysis_id`` only
    (ignoring unaccepted refresh candidates) and includes ``summary_override``
    and ``audit_notes_override``. Downstream consumers that commit against an
    active reading guard on this projection so accepting a candidate, replacing
    the active reading, or editing its overrides triggers a conflict before
    commit without colliding on an unaccepted background candidate.
    """
    index = load_index(workspace, document_id)
    review = load_review(workspace, document_id)
    active = _load_generated(workspace, document_id, index.get("active_analysis_id"))
    if active is None:
        return None
    return {
        "id": active.get("id"),
        "document_id": active.get("document_id"),
        "source_sha1": active.get("source_sha1"),
        "content_sha1": active.get("content_sha1"),
        "reading_profile": active.get("reading_profile", AUDIT_ENGAGEMENT),
        "reading_profile_version": active.get("reading_profile_version")
        or active.get("prompt_version")
        or "",
        "summary_override": review.get("summary_override"),
        "audit_notes_override": review.get("audit_notes_override"),
    }


def _authoritative_status(workspace: Workspace, document: dict) -> dict:
    result = default_status()
    index = load_index(workspace, document["id"])
    review = load_review(workspace, document["id"])
    active = _load_generated(workspace, document["id"], index.get("active_analysis_id"))
    result.update(
        analysis_run_state=index.get("run_state") or "idle",
        analysis_updated_at=index.get("updated_at"),
        analysis_review_state=review.get("review_state") or "not_applicable",
        has_analysis_overrides=bool(
            review.get("audit_notes_override") is not None
            or (
                not structured_summary(active)
                and review.get("summary_override") is not None
            )
        ),
        candidate_analysis_id=index.get("candidate_analysis_id"),
        analysis_resumable_run_id=index.get("resumable_run_id"),
    )
    from . import documents as document_service

    extraction = _read_json(
        workspace.root / "Documents" / ".extracted" / f"{document['id']}.json", {}
    )
    current_transcript_sha = document_service.transcript_sha1(extraction)

    def current(record: dict) -> bool:
        return (
            compatible_reading(workspace, record)
            and record.get("source_sha1") == document.get("sha1")
            and record.get("cache_identity") == cache_identity(
                str(document.get("sha1") or ""),
                extracted_text_sha(extraction) if extraction else "",
                prompt_version=prompt_version(workspace),
                prepared_media_set_hash=str(record.get("prepared_media_set_hash") or ""),
            )
        )

    if reading_profile(workspace) == ANNUAL_PLANNING:
        candidate = _load_generated(workspace, document["id"], index.get("candidate_analysis_id"))
        result["planning_candidate_current"] = bool(candidate and current(candidate))
    if active:
        result["analysis_vision_used"] = bool(active.get("vision_used"))
        result["analysis_coverage_state"] = (active.get("coverage") or {}).get("state", "none")
        result["analysis_validity_state"] = "current" if current(active) else "stale"
    search_manifest = _read_json(workspace.root / "Documents" / ".search" / document["id"] / "manifest.json", {})
    if search_manifest:
        from . import document_outline, document_search

        manifest_state = search_manifest.get("state") or "pending"
        derived_sha = derived_text_index_sha(active)
        if manifest_state == "unsupported" and not search_manifest.get("identity"):
            if (
                search_manifest.get("source_sha1") != document.get("sha1")
                or document.get("text_state") != "image_only"
                or bool(derived_sha)
                or bool(current_transcript_sha)
            ):
                result["search_index_state"] = "stale"
            else:
                result["search_index_state"] = "unsupported"
        else:
            runtime = embedding.status()
            runtime_mismatch = (
                search_manifest.get("embedding_model_sha256") != runtime.get("model_sha256")
                or int(search_manifest.get("embedding_dimension") or 0) != int(runtime.get("dimension") or 0)
                or search_manifest.get("tokenizer_version") != runtime.get("tokenizer_version")
            )
            chunker_mismatch = (
                search_manifest.get("search_chunker_version")
                != document_search.SEARCH_CHUNKER_VERSION
            )
            analysis_mismatch = search_manifest.get(
                "analysis_content_sha1", ""
            ) != derived_sha
            transcript_mismatch = (
                str(search_manifest.get("transcript_sha1") or "") != current_transcript_sha
            )
            expected_outline = (
                document_outline.outline_identity(extraction) if extraction else ""
            )
            outline_mismatch = (
                bool(expected_outline)
                and str(search_manifest.get("outline_identity") or "") != expected_outline
            )
            expected_notes_sha = section_notes_index_sha(workspace, document["id"])
            section_notes_mismatch = (
                str(search_manifest.get("section_notes_sha1") or "") != expected_notes_sha
            )
            if (
                search_manifest.get("source_sha1") != document.get("sha1")
                or runtime_mismatch
                or chunker_mismatch
                or analysis_mismatch
                or transcript_mismatch
                or outline_mismatch
                or section_notes_mismatch
            ):
                result["search_index_state"] = "stale"
            else:
                result["search_index_state"] = manifest_state
    elif (
        document.get("text_state") == "image_only"
        and not bool((active or {}).get("derived_text_markdown"))
        and not current_transcript_sha
    ):
        result["search_index_state"] = "unsupported"
    return result


def rebuild_status_catalog(workspace: Workspace) -> dict:
    with _catalog_lock:
        entries = {doc["id"]: _authoritative_status(workspace, doc) for doc in workspace.documents}
        payload = {"schema_version": STATUS_SCHEMA_VERSION,
                   "search_runtime_identity": embedding.runtime_identity(),
                   "analysis_prompt_version": prompt_version(workspace), "entries": entries}
        write_json_atomic(status_path(workspace), payload)
        return payload


def status_catalog(workspace: Workspace) -> dict:
    payload = _read_json(status_path(workspace), {})
    if (payload.get("schema_version") != STATUS_SCHEMA_VERSION
            or payload.get("search_runtime_identity") != embedding.runtime_identity()
            or payload.get("analysis_prompt_version") != prompt_version(workspace)
            or not isinstance(payload.get("entries"), dict)):
        return rebuild_status_catalog(workspace)
    return payload


def update_status(workspace: Workspace, document_id: str, **changes) -> dict:
    with _catalog_lock:
        catalog = status_catalog(workspace)
        entry = {**default_status(), **dict(catalog["entries"].get(document_id) or {}), **changes}
        catalog["entries"][document_id] = entry
        write_json_atomic(status_path(workspace), catalog)
        return entry


def remove_status(workspace: Workspace, document_id: str) -> None:
    with _catalog_lock:
        catalog = status_catalog(workspace)
        catalog["entries"].pop(document_id, None)
        write_json_atomic(status_path(workspace), catalog)


def inventory(workspace: Workspace) -> list[dict]:
    from . import document_classification

    entries = status_catalog(workspace)["entries"]
    return [
        {
            **doc,
            **default_status(),
            **dict(entries.get(doc["id"]) or {}),
            # Read from its sidecar rather than the document entry, so a listing
            # taken from a workspace handle that is a few revisions behind still
            # shows the type that was actually assigned.
            "classification": document_classification.classification(
                workspace, str(doc["id"])
            ),
        }
        for doc in workspace.documents
    ]


def repair_status(workspace: Workspace, document_id: str) -> dict:
    document = next((item for item in workspace.documents if item.get("id") == document_id), None)
    if document is None:
        raise WorkspaceError(f"Document '{document_id}' not found.")
    return update_status(workspace, document_id, **_authoritative_status(workspace, document))


def analysis_order_key(item: Mapping[str, object]) -> tuple[int, int, str]:
    """Source order for chunk analyses and group digests: first page, then kind.

    Chunk ids are not a source order across kinds. Text chunks are ``AC-0001``
    and visual pages ``VISUAL-0045-…``, so a string sort puts every visual page
    after every text chunk. Merge inputs are cut contiguously by budget, which
    made visual pages the first thing dropped and placed them out of page order
    inside a group. Ordering by first page keeps the document's own sequence;
    on a page carrying both, the text chunk comes first, and the id breaks any
    remaining tie deterministically.
    """
    pages = [
        int(page)
        for page in (item.get("pages") or [item.get("page")] or [])
        if page is not None and str(page).strip() != ""
    ]
    first_page = min(pages) if pages else 2**31 - 1
    kind = 1 if str(item.get("modality") or "") == "image" else 0
    return (first_page, kind, str(item.get("chunk_id") or ""))


def _pack_page_segments(
    pack: list[tuple[int, str, str]]
) -> tuple[str, list[dict]]:
    """Format one packed page group and its per-page offset segments."""
    if len(pack) == 1:
        page_no, page_text, origin = pack[0]
        segment: dict[str, object] = {
            "page": page_no,
            "start_character": 0,
            "end_character": len(page_text),
            "chunk_offset": 0,
            "length": len(page_text),
        }
        if origin != "extracted_text":
            segment["origin"] = origin
        return page_text, [segment]
    parts: list[str] = []
    segments: list[dict] = []
    offset = 0
    for index, (page_no, page_text, origin) in enumerate(pack):
        prefix = f"[[page {page_no}]]\n" if index == 0 else f"\n\n[[page {page_no}]]\n"
        parts.append(prefix)
        offset += len(prefix)
        segment = {
            "page": page_no,
            "start_character": 0,
            "end_character": len(page_text),
            "chunk_offset": offset,
            "length": len(page_text),
        }
        if origin != "extracted_text":
            segment["origin"] = origin
        segments.append(segment)
        parts.append(page_text)
        offset += len(page_text)
    return "".join(parts), segments


def _packed_length(pack: list[tuple[int, str, str]]) -> int:
    if len(pack) == 1:
        return len(pack[0][1])
    total = 0
    for index, (page_no, page_text, _origin) in enumerate(pack):
        prefix_len = len(f"[[page {page_no}]]\n") + (0 if index == 0 else 2)
        total += prefix_len + len(page_text)
    return total


def _page_chunk_source(page: Mapping[str, object]) -> tuple[str, str]:
    """Select the canonical text layer and origin for one page in analysis chunks.

    When a caller has not explicitly pinned ``origin`` (such as ``model_transcript``
    or legacy ``extracted_text``), structured ``markdown`` is preferred over raw
    ``pypdf`` ``text`` so map units read clean tables and de-headered prose.
    """
    explicit_origin = str(page.get("origin") or "")
    markdown = str(page.get("markdown") or "")
    if explicit_origin == "structured_markdown" and markdown.strip():
        return markdown, "structured_markdown"
    if not explicit_origin and markdown.strip():
        return markdown, "structured_markdown"
    return str(page.get("text") or ""), explicit_origin or "extracted_text"


def _unit_text_sha(text: str) -> str:
    return hashlib.sha1(str(text or "").encode("utf-8")).hexdigest()


def _attach_unit_keys(units: list[dict]) -> list[dict]:
    """Stamp content-addressed ``unit_text_sha`` and unique ``unit_key`` onto each unit."""
    seen: dict[str, int] = {}
    for unit in units:
        sha = _unit_text_sha(str(unit.get("text") or ""))
        occ = seen.get(sha, 0)
        seen[sha] = occ + 1
        unit["unit_text_sha"] = sha
        unit["unit_key"] = sha[:12] if occ == 0 else f"{sha[:12]}-{occ}"
    return units


def analysis_chunks(extracted: dict, max_characters: int = ANALYSIS_CHUNK_CHARACTERS) -> list[dict]:
    """Build complete, non-overlapping model chunks packing consecutive pages up to max_characters."""
    limit = max(1, int(max_characters))
    chunks: list[dict] = []
    pack: list[tuple[int, str, str]] = []

    def _flush_pack() -> None:
        nonlocal pack
        if not pack:
            return
        chunk_text, segments = _pack_page_segments(pack)
        pages = [page_no for page_no, _, _ in pack]
        chunks.append(
            {
                "id": f"AC-{len(chunks) + 1:04d}",
                "pages": pages,
                "page": pages[0],
                "start_character": 0,
                "end_character": len(chunk_text),
                "text": chunk_text,
                "segments": segments,
                "heading_path": [],
                "section_ids": [],
                "section_titles": [],
            }
        )
        pack = []

    for page in extracted.get("pages") or []:
        text, origin = _page_chunk_source(page)
        if not text:
            continue
        page_no = int(page["page"])
        if len(text) > limit:
            _flush_pack()
            start = 0
            while start < len(text):
                hard_end = min(len(text), start + limit)
                end = hard_end
                if hard_end < len(text):
                    boundary = max(
                        text.rfind("\n\n", start, hard_end),
                        text.rfind("\n", start, hard_end),
                    )
                    if boundary > start + limit // 2:
                        end = boundary + (2 if text[boundary : boundary + 2] == "\n\n" else 1)
                slice_text = text[start:end]
                segment: dict[str, object] = {
                    "page": page_no,
                    "start_character": start,
                    "end_character": end,
                    "chunk_offset": 0,
                    "length": len(slice_text),
                }
                if origin != "extracted_text":
                    segment["origin"] = origin
                chunks.append(
                    {
                        "id": f"AC-{len(chunks) + 1:04d}",
                        "pages": [page_no],
                        "page": page_no,
                        "start_character": start,
                        "end_character": end,
                        "text": slice_text,
                        "segments": [segment],
                        "heading_path": [],
                        "section_ids": [],
                        "section_titles": [],
                    }
                )
                start = end
            continue
        if pack and (
            page_no != pack[-1][0] + 1
            or _packed_length([*pack, (page_no, text, origin)]) > limit
        ):
            _flush_pack()
        pack.append((page_no, text, origin))

    _flush_pack()
    return _attach_unit_keys(chunks)


# (page_no, start_character, end_character, slice_text, origin)
_PageSpan = tuple[int, int, int, str, str]


@dataclass
class _SectionNode:
    section_id: str
    title: str
    level: int
    heading_path: list[str]
    own_spans: list[_PageSpan]
    children: list[_SectionNode] = field(default_factory=list)

    def all_spans(self) -> list[_PageSpan]:
        out = list(self.own_spans)
        for child in self.children:
            out.extend(child.all_spans())
        return out

    def all_sections(self) -> list[_SectionNode]:
        out = [self]
        for child in self.children:
            out.extend(child.all_sections())
        return out


@dataclass
class _AtomicBlock:
    spans: list[_PageSpan]
    sections: list[_SectionNode]


def _coalesce_spans(spans: list[_PageSpan]) -> list[_PageSpan]:
    """Merge adjacent contiguous spans on the same page with the same origin.

    Coalescing keeps one ``[[page N]]`` segment per page inside a packed unit
    and ensures that an internal heading heuristic change that does not move a
    unit's outer boundaries leaves its text — and therefore its
    ``unit_text_sha`` cache key — byte-identical.
    """
    merged: list[_PageSpan] = []
    for span in spans:
        if not span[3]:
            continue
        if merged:
            p_page, p_start, p_end, p_text, p_origin = merged[-1]
            c_page, c_start, c_end, c_text, c_origin = span
            if p_page == c_page and p_origin == c_origin and p_end == c_start:
                merged[-1] = (p_page, p_start, c_end, p_text + c_text, p_origin)
                continue
        merged.append(span)
    return merged


def _pack_spans(spans: list[_PageSpan]) -> tuple[str, list[dict]]:
    """Format coalesced page spans into chunk text plus exact per-page segments."""
    merged = _coalesce_spans(spans)
    if not merged:
        return "", []
    if len(merged) == 1:
        page_no, start_char, end_char, text, origin = merged[0]
        segment: dict[str, object] = {
            "page": page_no,
            "start_character": start_char,
            "end_character": end_char,
            "chunk_offset": 0,
            "length": len(text),
        }
        if origin != "extracted_text":
            segment["origin"] = origin
        return text, [segment]

    parts: list[str] = []
    segments: list[dict] = []
    offset = 0
    for index, (page_no, start_char, end_char, text, origin) in enumerate(merged):
        prefix = f"[[page {page_no}]]\n" if index == 0 else f"\n\n[[page {page_no}]]\n"
        parts.append(prefix)
        offset += len(prefix)
        segment = {
            "page": page_no,
            "start_character": start_char,
            "end_character": end_char,
            "chunk_offset": offset,
            "length": len(text),
        }
        if origin != "extracted_text":
            segment["origin"] = origin
        segments.append(segment)
        parts.append(text)
        offset += len(text)
    return "".join(parts), segments


def _packed_spans_length(spans: list[_PageSpan]) -> int:
    merged = _coalesce_spans(spans)
    if not merged:
        return 0
    if len(merged) == 1:
        return len(merged[0][3])
    total = 0
    for index, (page_no, _start, _end, text, _origin) in enumerate(merged):
        prefix_len = len(f"[[page {page_no}]]\n") + (0 if index == 0 else 2)
        total += prefix_len + len(text)
    return total


def _split_spans_at_paragraphs(
    spans: list[_PageSpan],
    sections: list[_SectionNode],
    limit: int,
) -> list[_AtomicBlock]:
    """Split an oversize leaf section at page, paragraph (``\\n\\n``), then line boundaries."""
    merged = _coalesce_spans(spans)
    blocks: list[_AtomicBlock] = []
    cur: list[_PageSpan] = []

    def _flush_cur() -> None:
        nonlocal cur
        if cur and "".join(item[3] for item in cur).strip():
            blocks.append(_AtomicBlock(list(cur), list(sections)))
        cur = []

    for span in merged:
        if _packed_spans_length([*cur, span]) <= limit:
            cur.append(span)
            continue
        if cur and _packed_spans_length([span]) <= limit:
            _flush_cur()
            cur.append(span)
            continue
        _flush_cur()
        page_no, start_char, _end_char, text, origin = span
        pos = 0
        while pos < len(text):
            hard_end = min(len(text), pos + limit)
            end = hard_end
            if hard_end < len(text):
                para = text.rfind("\n\n", pos, hard_end)
                line = text.rfind("\n", pos, hard_end)
                if para > pos + limit // 3:
                    end = para + 2
                elif line > pos + limit // 2:
                    end = line + 1
            piece = text[pos:end]
            if piece:
                part_span: _PageSpan = (
                    page_no,
                    start_char + pos,
                    start_char + end,
                    piece,
                    origin,
                )
                if end < len(text):
                    if piece.strip():
                        blocks.append(_AtomicBlock([part_span], list(sections)))
                else:
                    cur = [part_span]
            pos = end

    _flush_cur()
    return blocks


def _expand_section_node(node: _SectionNode, limit: int) -> list[_AtomicBlock]:
    """Keep a section whole whenever it fits ``limit``; otherwise split at sub-headings, then paragraphs."""
    spans = node.all_spans()
    if not spans or not "".join(item[3] for item in spans).strip():
        return []
    if _packed_spans_length(spans) <= limit:
        return [_AtomicBlock(spans, node.all_sections())]

    if node.children:
        blocks: list[_AtomicBlock] = []
        if node.own_spans and "".join(item[3] for item in node.own_spans).strip():
            if _packed_spans_length(node.own_spans) <= limit:
                blocks.append(_AtomicBlock(list(node.own_spans), [node]))
            else:
                blocks.extend(
                    _split_spans_at_paragraphs(node.own_spans, [node], limit)
                )
        for child in node.children:
            blocks.extend(_expand_section_node(child, limit))
        return blocks

    return _split_spans_at_paragraphs(spans, [node], limit)


def _common_heading_path(sections: list[_SectionNode]) -> list[str]:
    """The heading path every section in a unit shares, which may be empty.

    A unit packing ``1. Overview`` and ``2. Scope`` has no common path, and
    naming the first one would tell the model half its text sits under a
    heading it does not; ``section_titles`` says which sections it holds.
    """
    paths = [sec.heading_path for sec in sections if sec.heading_path]
    if not paths:
        return []
    if len(paths) == 1:
        return list(paths[0])
    prefix: list[str] = []
    for parts in zip(*paths):
        if len(set(parts)) == 1:
            prefix.append(parts[0])
        else:
            break
    return prefix


def analysis_units(
    outline: Mapping[str, object] | None,
    extracted: Mapping[str, object],
    max_characters: int = ANALYSIS_CHUNK_CHARACTERS,
) -> list[dict]:
    """Pack consecutive outline sections into bounded analysis units with stable content keys.

    A unit never splits a section unless that section alone exceeds
    ``max_characters``, in which case it splits first at child sub-headings and
    then at paragraph boundaries. Each unit carries its ``heading_path``, exact
    per-page ``segments``, and content-addressed ``unit_text_sha`` / ``unit_key``
    so an outline heuristic change that does not shift a unit's text leaves its
    cache key unchanged. Falls back to page packing when ``outline`` is absent
    or carries no sections.
    """
    limit = max(1, int(max_characters))
    page_map: dict[int, tuple[str, str]] = {}
    for page in extracted.get("pages") or []:
        if not isinstance(page, Mapping):
            continue
        text, origin = _page_chunk_source(page)
        if not text:
            continue
        page_no = int(page.get("page") or 0)
        if page_no >= 1:
            page_map[page_no] = (text, origin)
    if not page_map:
        return []

    raw_sections = (
        list(outline.get("sections") or [])
        if isinstance(outline, Mapping)
        else []
    )
    if not raw_sections:
        return analysis_chunks(dict(extracted), max_characters=limit)

    covered_pages: set[int] = set()
    roots: list[_SectionNode] = []
    stack: list[_SectionNode] = []

    for index, raw_sec in enumerate(raw_sections, start=1):
        if not isinstance(raw_sec, Mapping):
            continue
        start_page = int(raw_sec.get("start_page") or 0)
        end_page = int(raw_sec.get("end_page") or start_page)
        if start_page < 1 or end_page < start_page:
            continue
        start_off = raw_sec.get("start_offset")
        end_off = raw_sec.get("end_offset")
        spans: list[_PageSpan] = []
        for pno in range(start_page, end_page + 1):
            if pno not in page_map:
                continue
            page_text, origin = page_map[pno]
            lo = (
                max(0, min(len(page_text), int(start_off)))
                if pno == start_page and start_off is not None
                else 0
            )
            hi = (
                max(lo, min(len(page_text), int(end_off)))
                if pno == end_page and end_off is not None
                else len(page_text)
            )
            slice_text = page_text[lo:hi]
            if slice_text:
                spans.append((pno, lo, hi, slice_text, origin))
                covered_pages.add(pno)

        level = int(raw_sec.get("level") or 0)
        title = str(raw_sec.get("title") or "").strip()
        heading_path = [
            str(part).strip()
            for part in raw_sec.get("heading_path") or ([title] if title else [])
            if str(part).strip()
        ]
        node = _SectionNode(
            section_id=str(raw_sec.get("id") or f"S-{index:04d}"),
            title=title,
            level=level,
            heading_path=heading_path,
            own_spans=spans,
        )
        if raw_sec.get("front_matter") or level <= 0:
            stack.clear()
            roots.append(node)
        else:
            while stack and stack[-1].level >= level:
                stack.pop()
            if stack:
                stack[-1].children.append(node)
            else:
                roots.append(node)
            stack.append(node)

    # Guarantee zero silent page loss if an eligible page lies outside all
    # outline sections, placed where the page falls rather than after every
    # section: the first unit is the one asked for front-matter metadata, and
    # the reduction reads units in source order.
    def _first_page(node: _SectionNode) -> int:
        pages = [span[0] for span in node.all_spans()]
        return min(pages) if pages else 0

    for pno in sorted(page_map):
        if pno in covered_pages:
            continue
        page_text, origin = page_map[pno]
        title = f"Page {pno}"
        uncovered = _SectionNode(
            section_id=f"S-UNCOVERED-{pno:04d}",
            title=title,
            level=1,
            heading_path=[title],
            own_spans=[(pno, 0, len(page_text), page_text, origin)],
        )
        position = next(
            (
                index
                for index, root in enumerate(roots)
                if _first_page(root) > pno
            ),
            len(roots),
        )
        roots.insert(position, uncovered)

    blocks: list[_AtomicBlock] = []
    for root in roots:
        blocks.extend(_expand_section_node(root, limit))

    if not blocks:
        return analysis_chunks(dict(extracted), max_characters=limit)

    units: list[dict] = []
    pack_spans: list[_PageSpan] = []
    pack_sections: list[_SectionNode] = []

    def _flush() -> None:
        nonlocal pack_spans, pack_sections
        if not pack_spans:
            return
        chunk_text, segments = _pack_spans(pack_spans)
        if not chunk_text.strip():
            pack_spans = []
            pack_sections = []
            return
        pages = list(dict.fromkeys(int(seg["page"]) for seg in segments))
        dedup_sections: list[_SectionNode] = []
        seen_ids: set[str] = set()
        for sec in pack_sections:
            if sec.section_id not in seen_ids:
                seen_ids.add(sec.section_id)
                dedup_sections.append(sec)
        start_char = (
            int(segments[0]["start_character"]) if len(segments) == 1 else 0
        )
        end_char = (
            int(segments[0]["end_character"])
            if len(segments) == 1
            else len(chunk_text)
        )
        units.append(
            {
                "id": f"AC-{len(units) + 1:04d}",
                "pages": pages,
                "page": pages[0],
                "start_character": start_char,
                "end_character": end_char,
                "text": chunk_text,
                "segments": segments,
                "heading_path": _common_heading_path(dedup_sections),
                "section_ids": [sec.section_id for sec in dedup_sections],
                "section_titles": [
                    sec.title for sec in dedup_sections if sec.title
                ],
            }
        )
        pack_spans = []
        pack_sections = []

    for block in blocks:
        if pack_spans and _packed_spans_length([*pack_spans, *block.spans]) > limit:
            _flush()
        pack_spans.extend(block.spans)
        pack_sections.extend(block.sections)

    _flush()
    return _attach_unit_keys(units)


_MD_TABLE_SEP_ROW_RE = re.compile(
    r"[ \t]*\|?(?:[ \t]*:?-{3,}:?[ \t]*\|)+[ \t]*:?-{3,}:?[ \t]*\|?[ \t]*(?=\r?\n|$)"
)
_MD_ATX_PREFIX_RE = re.compile(r"[ \t]*#{1,6}[ \t]+")
_HTML_BR_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)
_HTML_INLINE_TAG_RE = re.compile(
    r"</?(?:u|sup|sub|b|i|em|strong)>", re.IGNORECASE
)
_MIN_NORMALIZED_MATCH_CHARS = 6


def normalized_index(text: str, *, markdown: bool = False) -> tuple[str, list[int]]:
    """Build a casefolded, whitespace-collapsed string with a per-character index map.

    Returns ``(normalized, positions)`` where ``positions[k]`` is the character
    index in ``text`` that produced ``normalized[k]``. When ``markdown=True``,
    Markdown structural/formatting syntax (ATX ``#`` prefixes, table pipes and
    separator rows, ``<br>`` tags, inline HTML emphasis tags, and ``**``/``__``/
    ``*``/``_``/`` ` `` emphasis markers) is ignored so plain-text excerpts quoted
    from Markdown tables or headings map back to their exact stored span.
    """
    source = str(text or "")
    n = len(source)
    chars: list[str] = []
    positions: list[int] = []
    prev_space = True

    def _emit_space(idx: int) -> None:
        nonlocal prev_space
        if not prev_space:
            chars.append(" ")
            positions.append(idx)
            prev_space = True

    def _emit_char(ch: str, idx: int) -> None:
        nonlocal prev_space
        for folded in ch.casefold():
            chars.append(folded)
            positions.append(idx)
        prev_space = False

    i = 0
    while i < n:
        ch = source[i]
        if markdown:
            if i == 0 or source[i - 1] == "\n":
                sep_match = _MD_TABLE_SEP_ROW_RE.match(source, i)
                if sep_match:
                    _emit_space(i)
                    i = sep_match.end()
                    continue
                atx_match = _MD_ATX_PREFIX_RE.match(source, i)
                if atx_match:
                    _emit_space(i)
                    i = atx_match.end()
                    continue
            if ch == "<":
                br_match = _HTML_BR_RE.match(source, i)
                if br_match:
                    _emit_space(i)
                    i = br_match.end()
                    continue
                tag_match = _HTML_INLINE_TAG_RE.match(source, i)
                if tag_match:
                    i = tag_match.end()
                    continue
            if ch == "|":
                _emit_space(i)
                i += 1
                continue
            if ch == "`":
                i += 1
                continue
            if ch in {"*", "_"}:
                if i + 1 < n and source[i + 1] == ch:
                    i += 2
                    continue
                prev_alnum = i > 0 and source[i - 1].isalnum()
                next_alnum = i + 1 < n and source[i + 1].isalnum()
                if not (prev_alnum and next_alnum):
                    i += 1
                    continue
        if ch.isspace():
            _emit_space(i)
            i += 1
            continue
        _emit_char(ch, i)
        i += 1

    if chars and chars[-1] == " ":
        chars.pop()
        positions.pop()
    return "".join(chars), positions


_MD_DOUBLE_MARK_RE = re.compile(r"\*\*|__|`")
_MD_SINGLE_MARK_RE = re.compile(r"(?<![^\W_])[*_]|[*_](?![^\W_])")


def markdown_plain_text(span: str) -> str:
    """The readable text of a stored Markdown span, with its syntax removed.

    A citation's ``excerpt`` is shown to the auditor, carried into evidence
    anchors, and searched for in the PDF's own text layer to draw highlights,
    so it must read as the document does — not as ``|**CFO**|50,000|<br>``.
    The exact stored span stays addressable through the citation's offsets and
    ``stored_excerpt_hash``. Mirrors what :func:`normalized_index` ignores.
    """
    text = _HTML_BR_RE.sub(" ", str(span or ""))
    text = _HTML_INLINE_TAG_RE.sub("", text)
    lines: list[str] = []
    for line in text.splitlines():
        separator = _MD_TABLE_SEP_ROW_RE.match(line)
        if separator and not line[separator.end():].strip():
            continue
        atx = _MD_ATX_PREFIX_RE.match(line)
        if atx:
            line = line[atx.end():]
        lines.append(line)
    text = "\n".join(lines).replace("|", " ")
    text = _MD_DOUBLE_MARK_RE.sub("", text)
    text = _MD_SINGLE_MARK_RE.sub("", text)
    return re.sub(r"\s+", " ", text).strip()


def map_span_to_raw_text(excerpt: str, raw_text: str) -> tuple[int, int] | None:
    """Map a validated Markdown excerpt back to an unambiguous raw ``text`` span.

    Returns ``(start, end)`` in ``raw_text`` only when the formatting-normalized
    excerpt appears exactly once in ``normalized_index(raw_text)``. Returns
    ``None`` when the span is ambiguous or diverges due to table column
    reordering or ``pypdf`` intra-word spacing.
    """
    needle, _ = normalized_index(excerpt, markdown=True)
    if not needle:
        return None
    haystack, positions = normalized_index(raw_text, markdown=False)
    if not haystack:
        return None
    first = haystack.find(needle)
    if first < 0:
        return None
    if haystack.find(needle, first + 1) >= 0:
        return None
    end_idx = first + len(needle) - 1
    return positions[first], positions[end_idx] + 1


def attach_raw_text_offsets(
    citations: list[dict], extracted: Mapping[str, object] | None
) -> list[dict]:
    """Attach unambiguous raw-text offsets onto ``structured_markdown`` citations."""
    if not citations or not isinstance(extracted, Mapping):
        return [dict(item) for item in citations or []]
    raw_by_page = {
        int(page.get("page") or 0): str(page.get("text") or "")
        for page in extracted.get("pages") or []
        if int(page.get("page") or 0) > 0 and str(page.get("text") or "")
    }
    output: list[dict] = []
    for raw in citations:
        item = dict(raw)
        if (
            str(item.get("origin") or "") == "structured_markdown"
            and item.get("raw_start_character") is None
        ):
            raw_text = raw_by_page.get(int(item.get("page") or 0), "")
            if raw_text:
                span = map_span_to_raw_text(str(item.get("excerpt") or ""), raw_text)
                if span is not None:
                    item["raw_start_character"] = span[0]
                    item["raw_end_character"] = span[1]
        output.append(item)
    return output


def _match_in_segment(
    excerpt: str,
    seg_text: str,
    seg_origin: str,
    norm_cache: dict[int, tuple[str, list[int]]],
    seg_key: int,
) -> tuple[int, int] | None:
    """Resolve ``excerpt`` against one segment, returning ``(rel_start, rel_end)``."""
    exact_idx = seg_text.find(excerpt)
    if exact_idx >= 0:
        return exact_idx, exact_idx + len(excerpt)
    if seg_origin != "structured_markdown":
        return None
    needle, _ = normalized_index(excerpt, markdown=True)
    if len(needle) < _MIN_NORMALIZED_MATCH_CHARS:
        return None
    cached = norm_cache.get(seg_key)
    if cached is None:
        cached = normalized_index(seg_text, markdown=True)
        norm_cache[seg_key] = cached
    haystack, positions = cached
    idx = haystack.find(needle)
    if idx < 0:
        return None
    return positions[idx], positions[idx + len(needle) - 1] + 1


def validate_citations(
    citations: list[dict],
    chunks: list[dict],
    source_sha1: str,
    *,
    raw_pages: Mapping[int, str] | None = None,
) -> list[dict]:
    allowed: dict[int, list[tuple[int, str, str, int]]] = {}
    seg_counter = 0
    for chunk in chunks:
        chunk_text = str(chunk.get("text") or "")
        segments = chunk.get("segments") or []
        if segments:
            for segment in segments:
                seg_page = int(segment["page"])
                seg_origin = str(segment.get("origin") or "extracted_text")
                seg_start = int(segment.get("start_character") or 0)
                if "text" in segment:
                    seg_text = str(segment.get("text") or "")
                else:
                    offset = int(segment.get("chunk_offset") or 0)
                    length = int(
                        segment.get("length")
                        if segment.get("length") is not None
                        else int(segment.get("end_character") or 0)
                        - seg_start
                    )
                    seg_text = chunk_text[offset : offset + max(0, length)]
                seg_counter += 1
                allowed.setdefault(seg_page, []).append(
                    (seg_counter, seg_text, seg_origin, seg_start)
                )
        else:
            for page in chunk.get("pages") or []:
                seg_counter += 1
                allowed.setdefault(int(page), []).append(
                    (
                        seg_counter,
                        chunk_text,
                        "extracted_text",
                        int(chunk.get("start_character") or 0),
                    )
                )
    sorted_pages = sorted(allowed)
    norm_cache: dict[int, tuple[str, list[int]]] = {}
    output, seen = [], set()
    for value in citations or []:
        try:
            reported_page = int(value.get("page"))
        except (TypeError, ValueError):
            continue
        # Older saved responses and some OpenAI-compatible providers use the
        # unambiguous synonym ``exact_excerpt``.  Normalize only when the
        # canonical field is absent, then subject it to the same page-scoped
        # containment gate below.  This is compatibility, not a weaker evidence
        # rule: paraphrases and out-of-chunk text are still dropped.
        excerpt = str(
            value.get("excerpt") or value.get("exact_excerpt") or ""
        ).strip()
        if not excerpt:
            continue
        resolved_page: int | None = None
        resolved_origin = "extracted_text"
        resolved_span: tuple[int, int] | None = None
        canonical_excerpt = excerpt
        # Prefer the reported page first (exact, then Markdown-normalized for
        # structured_markdown) so a plain-text quote from a table cell on page 2
        # with ``<br>`` markers stays on page 2 instead of jumping to a later
        # prose repetition on page 16; only fall back to other pages in the
        # chunk when the reported page has no match.
        for seg_key, seg_text, seg_origin, seg_start in allowed.get(reported_page, ()):
            exact_idx = seg_text.find(excerpt)
            if exact_idx >= 0:
                resolved_page = reported_page
                resolved_origin = seg_origin
                resolved_span = (seg_start + exact_idx, seg_start + exact_idx + len(excerpt))
                canonical_excerpt = excerpt
                break
        if resolved_page is None:
            for seg_key, seg_text, seg_origin, seg_start in allowed.get(reported_page, ()):
                if seg_origin != "structured_markdown":
                    continue
                matched = _match_in_segment(
                    excerpt, seg_text, seg_origin, norm_cache, seg_key
                )
                if matched is not None:
                    rel_start, rel_end = matched
                    resolved_page = reported_page
                    resolved_origin = seg_origin
                    resolved_span = (seg_start + rel_start, seg_start + rel_end)
                    canonical_excerpt = seg_text[rel_start:rel_end]
                    break
        if resolved_page is None:
            for candidate_page in sorted_pages:
                if candidate_page == reported_page:
                    continue
                for seg_key, seg_text, seg_origin, seg_start in allowed.get(candidate_page, ()):
                    exact_idx = seg_text.find(excerpt)
                    if exact_idx >= 0:
                        resolved_page = candidate_page
                        resolved_origin = seg_origin
                        resolved_span = (
                            seg_start + exact_idx,
                            seg_start + exact_idx + len(excerpt),
                        )
                        canonical_excerpt = excerpt
                        break
                if resolved_page is not None:
                    break
        if resolved_page is None:
            for candidate_page in sorted_pages:
                if candidate_page == reported_page:
                    continue
                for seg_key, seg_text, seg_origin, seg_start in allowed.get(candidate_page, ()):
                    if seg_origin != "structured_markdown":
                        continue
                    matched = _match_in_segment(
                        excerpt, seg_text, seg_origin, norm_cache, seg_key
                    )
                    if matched is not None:
                        rel_start, rel_end = matched
                        resolved_page = candidate_page
                        resolved_origin = seg_origin
                        resolved_span = (seg_start + rel_start, seg_start + rel_end)
                        canonical_excerpt = seg_text[rel_start:rel_end]
                        break
                if resolved_page is not None:
                    break
        if resolved_page is None or resolved_span is None:
            continue
        # ``canonical_excerpt`` is the exact stored span. On the Markdown layer
        # it can carry table pipes, ``**`` and ``<br>``; the excerpt kept is its
        # readable text, and the span itself is pinned by offsets and hash.
        shown_excerpt = (
            markdown_plain_text(canonical_excerpt) or canonical_excerpt
            if resolved_origin == "structured_markdown"
            else canonical_excerpt
        )
        key = (resolved_page, shown_excerpt)
        if key in seen:
            continue
        seen.add(key)
        entry: dict[str, object] = {
            "id": str(value.get("id") or len(output) + 1),
            "page": resolved_page,
            "excerpt": shown_excerpt,
            "excerpt_hash": hashlib.sha1(shown_excerpt.encode()).hexdigest(),
            "source_sha1": source_sha1,
            "start_character": resolved_span[0],
            "end_character": resolved_span[1],
        }
        if resolved_origin == "structured_markdown":
            entry["origin"] = "structured_markdown"
            entry["stored_excerpt_hash"] = hashlib.sha1(
                canonical_excerpt.encode()
            ).hexdigest()
            if raw_pages is not None:
                raw_page_text = str(raw_pages.get(resolved_page) or "")
                if raw_page_text:
                    raw_span = map_span_to_raw_text(canonical_excerpt, raw_page_text)
                    if raw_span is not None:
                        entry["raw_start_character"] = raw_span[0]
                        entry["raw_end_character"] = raw_span[1]
        elif resolved_origin == "model_transcript":
            entry["evidence_kind"] = "model_generated_transcription"
            entry["auditor_confirmed"] = False
        output.append(entry)
    return output


def validate_analysis_text(payload: dict) -> dict:
    """Normalize the required human-facing fields or reject an incomplete model response."""
    abstract = str(payload.get("abstract_markdown") or "").strip()
    summary = str(payload.get("summary_markdown") or "").strip()
    audit_notes = str(payload.get("audit_notes_markdown") or "").strip()
    missing = []
    if not summary:
        missing.append("summary_markdown")
    if not audit_notes:
        missing.append("audit_notes_markdown")
    if missing:
        raise ValueError(f"Required analysis {plural_word(len(missing), 'field')} were blank: {', '.join(missing)}")
    fields_to_check = [("summary_markdown", summary), ("audit_notes_markdown", audit_notes)]
    if abstract:
        fields_to_check.append(("abstract_markdown", abstract))
    for label, value in fields_to_check:
        ratio = non_latin_letter_ratio(value)
        if ratio > NARRATIVE_NON_LATIN_LIMIT:
            raise ValueError(
                f"{label} is not written in English: {round(ratio * 100)}% of its "
                "letters are outside the Latin script. Write the analysis in "
                "English regardless of the language of the source, and keep "
                "quoted source text in citation excerpts rather than the narrative."
            )
    result = {"summary_markdown": summary, "audit_notes_markdown": audit_notes}
    if abstract:
        result["abstract_markdown"] = abstract
    return result


def validate_analysis_map(payload: dict, chunks: list[dict], source_sha1: str) -> dict:
    """Validate map text and require at least one exact citation from supplied source."""
    output = validate_analysis_text(payload)
    citations = validate_citations(payload.get("citations") or [], chunks, source_sha1)
    if not citations:
        raise ValueError(
            "citations contained no exact excerpt from the supplied source chunk"
        )
    output["citations"] = citations
    return output


def persist_analysis(workspace: Workspace, document: dict, extracted: dict, output: dict,
                     *, provider: str | None, model: str | None, action: str = "analyze",
                     coverage: dict | None = None, agent_run_id: str | None = None,
                     unit_id: str | None = None, provenance: dict | None = None) -> dict:
    from .documents import utcnow
    document_id = document["id"]
    with document_lock(workspace, document_id):
        index, review = load_index(workspace, document_id), load_review(workspace, document_id)
        analysis_id = f"DA-{uuid.uuid4().hex[:12].upper()}"
        text_sha = extracted_text_sha(extracted)
        derived_text = str(output.get("derived_text_markdown") or "").strip()
        derived_text_sha256 = hashlib.sha256(
            derived_text.encode("utf-8")
        ).hexdigest()
        prepared_media_set_hash = str(
            output.get("prepared_media_set_hash") or ""
        )
        artifact = {
            "schema_version": ANALYSIS_SCHEMA_VERSION, "id": analysis_id,
            "document_id": document_id, "source_sha1": document["sha1"],
            "extracted_text_sha1": text_sha,
            "derived_text_markdown": derived_text,
            "derived_text_sha256": derived_text_sha256,
            "prepared_media_set_hash": prepared_media_set_hash,
            "cache_identity": cache_identity(
                document["sha1"],
                text_sha,
                prompt_version=prompt_version(workspace),
                prepared_media_set_hash=prepared_media_set_hash,
            ),
            "prompt_version": prompt_version(workspace), "provider": provider,
            "reading_profile": reading_profile(workspace),
            "reading_profile_version": prompt_version(workspace),
            **({"planning_reading": output["planning_reading"]}
               if output.get("planning_reading") else {}),
            "model": model, "generated_at": utcnow(),
            "vision_used": bool(output.get("vision_used")),
            "generation_profiles": list(
                output.get("generation_profiles") or []
            ),
            # Workflow provenance: which durable run and semantic unit produced
            # this artifact, so an interrupted commit is proven applied rather
            # than repeated into a second artifact.
            "agent_run_id": agent_run_id, "unit_id": unit_id,
            # The file model's block (framework 1c): the run unit's stamp, with
            # its worker and the parents its commit was guarded on.
            **({"provenance": dict(provenance)} if provenance else {}),
            "abstract_markdown": str(output.get("abstract_markdown") or "").strip(),
            "summary_markdown": str(output.get("summary_markdown") or "").strip(),
            "summary_origin": str(output.get("summary_origin") or "model"),
            "audit_notes_markdown": str(output.get("audit_notes_markdown") or "").strip(),
            "citations": list(output.get("citations") or []),
            # The generic field surface used by simple/non-cycle vouching, and
            # the records a schema-guided extraction states.
            "fields": dict(output.get("fields") or {}),
            "records": list(output.get("records") or []),
            # What a whole-document read found stated once for all its records.
            # Already folded into each record above; kept so the reading can
            # still say which facts were the document's rather than a line's.
            "document_fields": list(output.get("document_fields") or []),
            "analysis_profile": str(output.get("analysis_profile") or "standard"),
            # What vocabulary this extraction was made against. Exact-matched on
            # read, so a re-derived schema makes the analysis stale rather than
            # letting it be reinterpreted under fields it never saw.
            "schema_ref": dict(output.get("schema_ref") or {}),
            # The accumulating master a whole-document read was made against,
            # carried until its type is stamped. A read cannot hold a
            # ``schema_ref`` at the time it runs, because the version it would
            # name does not exist until every document of the type has been
            # read. Until the stamp adds one, a reading is a reading and not yet
            # evidence — which is the state ``has_usable_analysis`` reports and
            # ``has_evidence_reading`` distinguishes from "never read".
            "master_ref": str(output.get("master_ref") or ""),
            # Which type's vocabulary that master belongs to. ``master_ref`` is a
            # content hash and names no type, so without this a retyped document
            # would look already-read: its reading is present and its hash is
            # whatever it was, and the correction would be half-applied — the
            # label changes and the reading still holds values read under the
            # type the auditor rejected. This is the same question
            # ``is_current_for`` asks of a stamped extraction, asked of one that
            # is not stamped yet.
            "master_type": str(output.get("master_type") or ""),
            "coverage": coverage or {"state": "complete", "analyzed_pages": [int(p["page"]) for p in extracted.get("pages") or [] if p.get("text")], "omitted_pages": []},
        }
        artifact["content_sha1"] = analysis_content_sha1(artifact)
        write_json_atomic(_generated_path(workspace, document_id, analysis_id), artifact)
        if action == "refresh" and index.get("active_analysis_id"):
            index["candidate_analysis_id"] = analysis_id
        elif index.get("active_analysis_id") and (
            review.get("audit_notes_override") is not None
            or (reading_profile(workspace) == ANNUAL_PLANNING and review.get("review_state") == "reviewed")
            or (
                not structured_summary(artifact)
                and review.get("summary_override") is not None
            )
        ):
            index["candidate_analysis_id"] = analysis_id
        else:
            index["active_analysis_id"] = analysis_id
            index["candidate_analysis_id"] = None
            if review["review_state"] == "not_applicable":
                review["review_state"] = "needs_review"
                review["revision"] += 1
                review["updated_at"] = utcnow()
                write_json_atomic(_review_path(workspace, document_id), review)
        index.update(revision=int(index.get("revision") or 0) + 1, run_state="idle",
                     resumable_run_id=None, updated_at=utcnow())
        write_json_atomic(_index_path(workspace, document_id), index)
        if derived_text:
            update_status(
                workspace, document_id, search_index_state="pending"
            )
        update_status(workspace, document_id, **_authoritative_status(workspace, document))
        return load_analysis(workspace, document_id, document=document)


def stamp_schema_ref(
    workspace: Workspace, document_id: str, schema_ref: Mapping[str, object]
) -> dict | None:
    """Back-stamp a finished type's schema onto one of its readings.

    The reading's own content does not move — ``analysis_content_sha1`` covers
    what the document states and deliberately not which vocabulary version names
    it — so stamping is provenance rather than a second analysis. That is the
    whole reason the version can be deferred: *this is the vocabulary that
    emerged from reading these N documents*, applied once the N are known.

    Returns the updated artifact, or None where there is nothing to stamp.

    **The candidate first, in the same order** :func:`generated_record` **reads
    them.** A forced re-read lands as a candidate over the active artifact it is
    replacing, and that candidate is the reading the master was accumulated from
    — so stamping the active one back-stamped the reading being superseded and
    left the new one carrying no schema reference at all. Every capability
    downstream asks ``generated_record``, so the type finished its stamp with
    none of its readings usable as evidence.
    """

    with document_lock(workspace, document_id):
        index = load_index(workspace, document_id)
        analysis_id = str(
            index.get("candidate_analysis_id") or index.get("active_analysis_id") or ""
        )
        artifact = _load_generated(workspace, document_id, analysis_id)
        if artifact is None:
            return None
        artifact["schema_ref"] = dict(schema_ref or {})
        write_json_atomic(
            _generated_path(workspace, document_id, analysis_id), artifact
        )
        return artifact


def has_material_override(
    generated: Mapping[str, object] | None,
    review: Mapping[str, object] | None,
) -> bool:
    """Whether ``review`` carries an override that actually differs from ``generated``.

    Saving a review form can persist ``summary_override`` / ``audit_notes_override``
    verbatim from the generated Markdown without any human edit. Those unchanged
    copies must not discard structured ``planning_reading`` fields, while any
    actual edit continues to supersede them.
    """
    if not generated or not review:
        return False
    if not structured_summary(generated) and review.get("summary_override") is not None:
        if str(review.get("summary_override") or "").strip() != str(
            generated.get("summary_markdown") or ""
        ).strip():
            return True
    if review.get("audit_notes_override") is not None:
        if str(review.get("audit_notes_override") or "").strip() != str(
            generated.get("audit_notes_markdown") or ""
        ).strip():
            return True
    return False


def load_analysis(
    workspace: Workspace,
    document_id: str,
    *,
    document: dict | None = None,
    with_status: bool = True,
) -> dict:
    """One document's analysis: the effective artifact, the candidate, the
    review, and — unless ``with_status`` is off — its authoritative status.

    The status re-reads the index, the review, the active artifact and the
    extraction to describe where the analysis stands. A reader after the
    records alone — the cycle-evidence read walks every document for them —
    pays that second read for a catalogue it never opens; it asks without.
    """
    if document is None:
        document = next((item for item in workspace.documents if item.get("id") == document_id), None)
    if document is None:
        raise WorkspaceError(f"Document '{document_id}' not found.")
    index, review = load_index(workspace, document_id), load_review(workspace, document_id)
    generated = _load_generated(workspace, document_id, index.get("active_analysis_id"))
    candidate = _load_generated(workspace, document_id, index.get("candidate_analysis_id"))
    effective = None
    if generated:
        effective = {
            **generated,
            # A projected summary has no auditor-authored override channel.
            "summary_markdown": (
                generated.get("summary_markdown", "")
                if structured_summary(generated)
                else review.get("summary_override")
                if review.get("summary_override") is not None
                else generated.get("summary_markdown", "")
            ),
            "audit_notes_markdown": (
                review.get("audit_notes_override")
                if review.get("audit_notes_override") is not None
                else generated.get("audit_notes_markdown", "")
            ),
        }
        # Edited Markdown can supersede any of the model's structured points.
        # The unchanged original remains available on the generated record.
        if has_material_override(generated, review):
            effective.pop("planning_reading", None)
    return {"document_id": document_id, "index_revision": index["revision"],
            "review_revision": review["revision"], "generated": generated,
            "effective": effective, "candidate": candidate, "review": review,
            "status": _authoritative_status(workspace, document) if with_status else None}


def patch_review(workspace: Workspace, document_id: str, payload: dict) -> dict:
    document = next((item for item in workspace.documents if item.get("id") == document_id), None)
    if document is None:
        raise WorkspaceError(f"Document '{document_id}' not found.")
    with document_lock(workspace, document_id):
        if not load_index(workspace, document_id).get("active_analysis_id"):
            raise WorkspaceError("Analyse the document before editing its analysis.")
        review = load_review(workspace, document_id)
        if int(payload.get("review_revision", -1)) != int(review["revision"]):
            raise AnalysisConflict("Document analysis review changed; reload it before saving.")
        active = _load_generated(
            workspace,
            document_id,
            load_index(workspace, document_id).get("active_analysis_id"),
        ) or {}
        if (
            structured_summary(active)
            and payload.get("summary_markdown") is not None
        ):
            raise WorkspaceError(
                "A structured summary is rendered from the extracted records "
                "and cannot be edited."
            )
        for request_key, storage_key in (("summary_markdown", "summary_override"), ("audit_notes_markdown", "audit_notes_override")):
            if request_key in payload:
                value = payload[request_key]
                review[storage_key] = None if value is None else str(value)
        from .documents import utcnow
        if "review_state" in payload:
            state = str(payload["review_state"])
            if state not in {"needs_review", "reviewed"}:
                raise WorkspaceError("Unknown document analysis review state.")
            review["review_state"] = state
            if state == "reviewed":
                # The person's act (framework 1e): who reviewed it, and what
                # the analysis said then, so a later regeneration or edit
                # reads as changed since review.
                from .workspaces import _editor_id

                review["reviewed_by"] = _editor_id()
                review["reviewed_at"] = utcnow()
                review["reviewed_sha1"] = reviewed_content_sha1(workspace, document_id, review)
            else:
                for key in ("reviewed_by", "reviewed_sha1"):
                    review.pop(key, None)
        review.update(revision=review["revision"] + 1, updated_at=utcnow())
        write_json_atomic(_review_path(workspace, document_id), review)
        update_status(workspace, document_id, **_authoritative_status(workspace, document))
        return load_analysis(workspace, document_id, document=document)


def reviewed_content_sha1(workspace: Workspace, document_id: str, review: Mapping) -> str:
    """What a reviewer of a document's analysis reads: the generated analysis
    and the auditor's overrides of it, not when or by whom."""

    return hashlib.sha1(
        json.dumps(
            {
                "generated": generated_projection(workspace, document_id),
                "summary_override": review.get("summary_override"),
                "audit_notes_override": review.get("audit_notes_override"),
            },
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        ).encode("utf-8")
    ).hexdigest()


def set_review_state(workspace: Workspace, document_id: str, state: str) -> dict:
    """Mark a document's analysis reviewed, or as needing review again."""

    review = load_review(workspace, document_id)
    return patch_review(
        workspace, document_id, {"review_revision": review["revision"], "review_state": state}
    )


def accept_candidate(workspace: Workspace, document_id: str, payload: dict) -> dict:
    document = next((item for item in workspace.documents if item.get("id") == document_id), None)
    if document is None:
        raise WorkspaceError(f"Document '{document_id}' not found.")
    with document_lock(workspace, document_id):
        index, review = load_index(workspace, document_id), load_review(workspace, document_id)
        if int(payload.get("index_revision", -1)) != index["revision"] or int(payload.get("review_revision", -1)) != review["revision"]:
            raise AnalysisConflict("Document analysis changed; reload it before accepting the candidate.")
        candidate = index.get("candidate_analysis_id")
        if not candidate or not _generated_path(workspace, document_id, candidate).exists():
            raise WorkspaceError("No analysis candidate is awaiting review.")
        candidate_artifact = _load_generated(workspace, document_id, candidate)
        if not candidate_artifact or candidate_artifact.get("source_sha1") != document.get("sha1"):
            raise WorkspaceError("The analysis candidate belongs to an earlier document source and cannot be accepted.")
        if (reading_profile(workspace) == ANNUAL_PLANNING
                and not _authoritative_status(workspace, document)["planning_candidate_current"]):
            raise WorkspaceError("Refresh this candidate using the current workspace reading profile.")
        from .documents import utcnow
        review.setdefault("decisions", []).append({"candidate_analysis_id": candidate, "decision": "accepted", "at": utcnow()})
        review.update(revision=review["revision"] + 1, review_state="needs_review", updated_at=utcnow())
        write_json_atomic(_review_path(workspace, document_id), review)
        index.update(active_analysis_id=candidate, candidate_analysis_id=None,
                     revision=index["revision"] + 1, updated_at=utcnow())
        write_json_atomic(_index_path(workspace, document_id), index)
        update_status(workspace, document_id, **_authoritative_status(workspace, document))
        return load_analysis(workspace, document_id, document=document)


def set_run_state(workspace: Workspace, document_id: str, state: str,
                  *, run_id: str | None = None, resumable: bool = False) -> None:
    with document_lock(workspace, document_id):
        index = load_index(workspace, document_id)
        index.update(run_state=state, resumable_run_id=run_id if resumable else None,
                     revision=index["revision"] + 1)
        from .documents import utcnow
        index["updated_at"] = utcnow()
        write_json_atomic(_index_path(workspace, document_id), index)
        update_status(workspace, document_id, analysis_run_state=state,
                      analysis_resumable_run_id=index["resumable_run_id"], analysis_updated_at=index["updated_at"])


def invalidate_for_replacement(
    workspace: Workspace,
    document_id: str,
    *,
    preserve_for_reextract: bool = False,
) -> None:
    index = load_index(workspace, document_id)
    if index.get("active_analysis_id"):
        update_status(
            workspace, document_id, analysis_validity_state="stale", search_index_state="pending",
            **({"planning_candidate_current": False} if reading_profile(workspace) == ANNUAL_PLANNING else {}),
        )
    else:
        update_status(workspace, document_id, search_index_state="pending")
    if not preserve_for_reextract:
        doc = next(
            (item for item in workspace.documents if str(item.get("id")) == str(document_id)),
            None,
        )
        source_sha = str((doc or {}).get("sha1") or "")
        prune_section_notes(workspace, document_id, source_sha1=source_sha or None)


def section_notes_dir(workspace: Workspace, document_id: str) -> Path:
    return _root(workspace, document_id) / "sections"


def _validated_unit_sha(unit_text_sha: str) -> str:
    cleaned = str(unit_text_sha or "").strip().lower()
    if not _SECTION_NOTE_SHA_RE.fullmatch(cleaned):
        raise WorkspaceError("Invalid section note unit_text_sha.")
    return cleaned


def section_note_path(
    workspace: Workspace, document_id: str, unit_text_sha: str
) -> Path:
    return section_notes_dir(workspace, document_id) / f"{_validated_unit_sha(unit_text_sha)}.json"


def section_note_cache_key(
    *,
    unit_text_sha: str,
    worker_id: str,
    worker_hash: str,
    prompt_hash: str,
    model_profile_hash: str,
) -> str:
    """Content-addressed cache key for one durable section note (eval §5.4)."""
    payload = {
        "schema_version": SECTION_NOTE_SCHEMA_VERSION,
        "unit_text_sha": str(unit_text_sha or ""),
        "worker_id": str(worker_id or ""),
        "worker_hash": str(worker_hash or ""),
        "prompt_hash": str(prompt_hash or ""),
        "model_profile_hash": str(model_profile_hash or ""),
    }
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def section_note_size_characters(note: Mapping[str, object]) -> int:
    """Measure serialized size of a section note excluding verbatim citation excerpts."""
    compact = {
        key: note.get(key)
        for key in (
            "purpose",
            "requirements",
            "defined_terms",
            "roles",
            "cross_references",
            "exceptions",
            "governance",
            "notes",
        )
        if note.get(key) not in (None, "", [], {})
    }
    if not compact:
        compact = {
            "summary_markdown": str(note.get("summary_markdown") or ""),
            "audit_notes_markdown": str(note.get("audit_notes_markdown") or ""),
        }
    return len(json.dumps(compact, ensure_ascii=False, separators=(",", ":")))


def _format_citation_markers(citation_ids: object) -> str:
    if isinstance(citation_ids, str):
        ids = [citation_ids.strip()] if citation_ids.strip() else []
    elif isinstance(citation_ids, (list, tuple)):
        ids = [str(item).strip() for item in citation_ids if str(item).strip()]
    else:
        ids = []
    seen: list[str] = []
    for cid in ids:
        if cid not in seen:
            seen.append(cid)
    return " ".join(f"[{cid}]" for cid in seen)


def render_section_note_markdown(note: Mapping[str, object]) -> tuple[str, str]:
    """Deterministically render ``(summary_markdown, audit_notes_markdown)`` from a typed note.

    Used so existing group-merge and final-reduction stages consume rich
    structured section summaries with intact ``[citation_id]`` markers without
    changing the reduction contract.
    """
    heading_path = [str(p).strip() for p in note.get("heading_path") or [] if str(p).strip()]
    section_titles = [str(t).strip() for t in note.get("section_titles") or [] if str(t).strip()]
    heading = (
        " > ".join(heading_path)
        if heading_path
        else ("; ".join(section_titles[:4]) if section_titles else "Section Summary")
    )
    sections: list[str] = [f"## {heading}"]
    purpose = str(note.get("purpose") or "").strip()
    if purpose:
        sections.append(purpose)

    governance = note.get("governance")
    if isinstance(governance, Mapping):
        gov_parts: list[str] = []
        for field_key, label in (
            ("issuer", "Issuer"),
            ("owner", "Owner"),
            ("version", "Version"),
            ("status", "Status"),
            ("approval_date", "Approval date"),
            ("effective_date", "Effective date"),
            ("review_date", "Review date"),
        ):
            val = str(governance.get(field_key) or "").strip()
            if val:
                gov_parts.append(f"{label}: {val}")
        if gov_parts:
            markers = _format_citation_markers(
                governance.get("citation_ids") or governance.get("citation_id")
            )
            suffix = f" {markers}" if markers else ""
            sections.append(f"**Governance:** {'; '.join(gov_parts)}.{suffix}")

    requirements = [
        item for item in note.get("requirements") or [] if isinstance(item, Mapping)
    ]
    if requirements:
        lines = ["### Requirements"]
        for req in requirements:
            actor = str(req.get("actor") or "").strip()
            action = str(req.get("action") or "").strip()
            if not action:
                continue
            lead = f"**{actor}:** {action}" if actor else action
            details: list[str] = []
            timing = str(req.get("timing_or_frequency") or "").strip()
            threshold = str(req.get("threshold") or "").strip()
            evidence = str(req.get("evidence_expected") or "").strip()
            if timing:
                details.append(f"timing: {timing}")
            if threshold:
                details.append(f"threshold: {threshold}")
            if evidence:
                details.append(f"evidence: {evidence}")
            detail_str = f" ({'; '.join(details)})" if details else ""
            markers = _format_citation_markers(
                req.get("citation_ids") or req.get("citation_id")
            )
            suffix = f" {markers}" if markers else ""
            lines.append(f"- {lead}{detail_str}{suffix}")
        if len(lines) > 1:
            sections.append("\n".join(lines))

    roles = [item for item in note.get("roles") or [] if isinstance(item, Mapping)]
    if roles:
        lines = ["### Roles"]
        for item in roles:
            role = str(item.get("role") or "").strip()
            resp = str(item.get("responsibilities") or "").strip()
            if not role and not resp:
                continue
            markers = _format_citation_markers(
                item.get("citation_ids") or item.get("citation_id")
            )
            suffix = f" {markers}" if markers else ""
            body = f"**{role}:** {resp}" if role and resp else (role or resp)
            lines.append(f"- {body}{suffix}")
        if len(lines) > 1:
            sections.append("\n".join(lines))

    defined_terms = [
        item for item in note.get("defined_terms") or [] if isinstance(item, Mapping)
    ]
    if defined_terms:
        lines = ["### Defined Terms"]
        for item in defined_terms:
            term = str(item.get("term") or "").strip()
            defn = str(item.get("definition") or "").strip()
            if not term and not defn:
                continue
            markers = _format_citation_markers(
                item.get("citation_ids") or item.get("citation_id")
            )
            suffix = f" {markers}" if markers else ""
            body = f"**{term}:** {defn}" if term and defn else (term or defn)
            lines.append(f"- {body}{suffix}")
        if len(lines) > 1:
            sections.append("\n".join(lines))

    exceptions = [
        item for item in note.get("exceptions") or [] if isinstance(item, Mapping)
    ]
    if exceptions:
        lines = ["### Exceptions"]
        for item in exceptions:
            cond = str(item.get("condition") or "").strip()
            handling = str(item.get("approval_or_handling") or "").strip()
            if not cond and not handling:
                continue
            markers = _format_citation_markers(
                item.get("citation_ids") or item.get("citation_id")
            )
            suffix = f" {markers}" if markers else ""
            body = f"{cond} — {handling}" if cond and handling else (cond or handling)
            lines.append(f"- {body}{suffix}")
        if len(lines) > 1:
            sections.append("\n".join(lines))

    cross_refs = [
        item for item in note.get("cross_references") or [] if isinstance(item, Mapping)
    ]
    if cross_refs:
        lines = ["### Cross-References"]
        for item in cross_refs:
            target = str(item.get("target") or "").strip()
            context = str(item.get("context") or "").strip()
            if not target and not context:
                continue
            markers = _format_citation_markers(
                item.get("citation_ids") or item.get("citation_id")
            )
            suffix = f" {markers}" if markers else ""
            body = f"**{target}:** {context}" if target and context else (target or context)
            lines.append(f"- {body}{suffix}")
        if len(lines) > 1:
            sections.append("\n".join(lines))

    summary_markdown = "\n\n".join(sections).strip()
    notes_text = str(note.get("notes") or "").strip()
    if not notes_text:
        notes_text = (
            "No specific drafting or control-design observations were identified "
            "from the supplied text. Operating effectiveness was not assessed."
        )
    return summary_markdown, notes_text


def save_section_note(
    workspace: Workspace, document_id: str, note: Mapping[str, object]
) -> dict:
    """Persist one durable section note under ``Documents/.analysis/<id>/sections/``."""
    unit_sha = _validated_unit_sha(str(note.get("unit_text_sha") or ""))
    record = {
        "schema_version": SECTION_NOTE_SCHEMA_VERSION,
        **dict(note),
        "document_id": str(document_id),
        "unit_text_sha": unit_sha,
    }
    with document_lock(workspace, document_id):
        write_json_atomic(section_note_path(workspace, document_id, unit_sha), record)
    return record


def load_section_note(
    workspace: Workspace,
    document_id: str,
    unit_text_sha: str,
    *,
    cache_key: str | None = None,
    source_sha1: str | None = None,
) -> dict | None:
    """Load one durable section note if it exists and matches the requested key."""
    try:
        path = section_note_path(workspace, document_id, unit_text_sha)
    except WorkspaceError:
        return None
    if not path.exists():
        return None
    data = _read_json(path, {})
    if not isinstance(data, dict) or not data:
        return None
    if int(data.get("schema_version") or 0) != SECTION_NOTE_SCHEMA_VERSION:
        return None
    if str(data.get("unit_text_sha") or "").lower() != str(unit_text_sha).strip().lower():
        return None
    if cache_key is not None and str(data.get("cache_key") or "") != str(cache_key):
        return None
    if source_sha1 is not None and str(data.get("source_sha1") or "") != str(source_sha1):
        return None
    return data


def list_section_notes(workspace: Workspace, document_id: str) -> list[dict]:
    """Return all durable section notes persisted for ``document_id`` in source order."""
    directory = section_notes_dir(workspace, document_id)
    if not directory.exists():
        return []
    notes: list[dict] = []
    for path in sorted(directory.glob("*.json")):
        data = _read_json(path, {})
        if (
            isinstance(data, dict)
            and int(data.get("schema_version") or 0) == SECTION_NOTE_SCHEMA_VERSION
            and str(data.get("unit_text_sha") or "")
        ):
            notes.append(data)
    notes.sort(key=analysis_order_key)
    return notes


def current_section_notes(workspace: Workspace, document_id: str) -> list[dict]:
    """Section notes confirmed against the document's current source version.

    A replacement keeps the previous version's notes so unchanged units can
    reuse theirs; an analysis that reuses one re-resolves its citations and
    re-stamps its ``source_sha1``. Until then a note may describe text the
    current version no longer has, so readers that present notes as what the
    document says — search above all — take only these.
    """
    document = next(
        (item for item in workspace.documents if str(item.get("id")) == str(document_id)),
        None,
    )
    source_sha1 = str((document or {}).get("sha1") or "")
    if not source_sha1:
        return []
    return [
        note
        for note in list_section_notes(workspace, document_id)
        if str(note.get("source_sha1") or "") == source_sha1
        and compatible_reading(workspace, note)
    ]


def section_notes_index_sha(workspace: Workspace, document_id: str) -> str:
    """Stable content digest of a document's durable section notes for search indexing.

    Returns ``""`` when no durable section notes exist, so a document without
    section notes keeps its exact search-index identity and a narrative
    analysis without section notes never stales the index (step 1.1).
    """
    notes = current_section_notes(workspace, document_id)
    if not notes:
        return ""
    digest_items = []
    for note in sorted(notes, key=lambda item: str(item.get("unit_text_sha") or "")):
        material = {
            **({"planning_reading": note["planning_reading"]} if note.get("planning_reading") else {}),
            "purpose": note.get("purpose") or "",
            "requirements": note.get("requirements") or [],
            "defined_terms": note.get("defined_terms") or [],
            "roles": note.get("roles") or [],
            "cross_references": note.get("cross_references") or [],
            "exceptions": note.get("exceptions") or [],
            "governance": note.get("governance") or {},
            "notes": note.get("notes") or "",
            "citations": note.get("citations") or [],
            "heading_path": note.get("heading_path") or [],
        }
        digest_items.append(
            {
                "unit_text_sha": str(note.get("unit_text_sha") or ""),
                "cache_key": str(note.get("cache_key") or ""),
                "source_sha1": str(note.get("source_sha1") or ""),
                "content_sha1": hashlib.sha1(
                    json.dumps(
                        material,
                        sort_keys=True,
                        ensure_ascii=False,
                        separators=(",", ":"),
                    ).encode("utf-8")
                ).hexdigest(),
            }
        )
    payload = {"version": SECTION_NOTE_INDEX_VERSION, "notes": digest_items}
    return hashlib.sha1(
        json.dumps(
            payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
    ).hexdigest()


def prune_section_notes(
    workspace: Workspace,
    document_id: str,
    *,
    source_sha1: str | None = None,
    keep_unit_shas: Iterable[str] | None = None,
) -> int:
    """Remove obsolete section notes on document replacement (eval §5.10).

    When ``keep_unit_shas`` is supplied (from the newly extracted document's
    section units), notes whose ``unit_text_sha`` still matches an unchanged
    section are retained and re-stamped with the new ``source_sha1`` so a
    revised policy re-maps only the units whose text changed; every other note
    is deleted. Without ``keep_unit_shas``, every note whose ``source_sha1``
    does not match ``source_sha1`` is deleted.
    """
    directory = section_notes_dir(workspace, document_id)
    if not directory.exists():
        return 0
    keep_set = (
        {str(sha).strip().lower() for sha in keep_unit_shas if str(sha).strip()}
        if keep_unit_shas is not None
        else None
    )
    removed = 0
    with document_lock(workspace, document_id):
        for path in list(directory.glob("*.json")):
            data = _read_json(path, {})
            unit_sha = str(data.get("unit_text_sha") or path.stem).strip().lower()
            if keep_set is not None:
                if unit_sha not in keep_set:
                    path.unlink(missing_ok=True)
                    removed += 1
                    continue
                if source_sha1 and str(data.get("source_sha1") or "") != str(source_sha1):
                    refreshed_citations = [
                        {**dict(cit), "source_sha1": str(source_sha1)}
                        if isinstance(cit, Mapping)
                        else cit
                        for cit in data.get("citations") or []
                    ]
                    updated = {
                        **data,
                        "source_sha1": str(source_sha1),
                        "citations": refreshed_citations,
                    }
                    write_json_atomic(path, updated)
            elif source_sha1 is not None:
                if str(data.get("source_sha1") or "") != str(source_sha1):
                    path.unlink(missing_ok=True)
                    removed += 1
            else:
                path.unlink(missing_ok=True)
                removed += 1
    return removed


def remove_sidecars(workspace: Workspace, document_id: str) -> None:
    import shutil
    shutil.rmtree(_root(workspace, document_id), ignore_errors=True)
    remove_status(workspace, document_id)


def compact_artifact(workspace: Workspace, document_id: str) -> dict | None:
    analysis = load_analysis(workspace, document_id)
    if not analysis["effective"] or analysis["status"]["analysis_validity_state"] != "current":
        return None
    effective = analysis["effective"]
    document = next(item for item in workspace.documents if item["id"] == document_id)
    return {"document_id": document_id, "title": document.get("title"),
            "source_sha1": document.get("sha1"), "analysis_id": effective["id"],
            "review_state": analysis["review"].get("review_state"),
            "abstract_markdown": effective.get("abstract_markdown", ""),
            "summary_markdown": effective.get("summary_markdown", ""),
            "audit_notes_markdown": effective.get("audit_notes_markdown", ""),
            "derived_text_markdown": effective.get(
                "derived_text_markdown", ""
            ),
            "derived_text_sha256": effective.get(
                "derived_text_sha256", ""
            ),
            "vision_used": bool(effective.get("vision_used")),
            "generation_profiles": effective.get(
                "generation_profiles", []
            ),
            "citations": effective.get("citations", []), "coverage": effective.get("coverage", {}),
            "has_overrides": analysis["status"]["has_analysis_overrides"],
            "summary_overridden": bool(
                not structured_summary(effective)
                and analysis["review"].get("summary_override") is not None
            ),
            "audit_notes_overridden": analysis["review"].get("audit_notes_override") is not None}
