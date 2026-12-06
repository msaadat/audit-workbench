"""Skills: auditor-authored capabilities, declared as data.

Framework step 3, slice S1 (docs/agentic-audit-framework.md, "Skills in
chunks"). A skill is a folder, much as in coding agents:

- ``SKILL.md`` — YAML front matter (name, description, mode, output kind,
  declared inputs) and the instructions in plain language;
- ``schema.json`` — the output schema a ``single`` skill's answer must match,
  in the subset of JSON Schema :func:`validate_against` implements;
- ``script.py`` — a ``script`` skill's Polars code, run through
  :func:`sandbox.run` with no model call;
- an ``over_notes`` skill has no file of its own beyond the two above: it
  names the section-note fields it reads (``note_fields``) and is run once per
  document over that document's notes, supplying only the reduction;
- ``example.json`` — optionally, one sample input and its accepted output.

A skill lives in the workspace (``Skills/<name>/``) or is reusable across the
owner's engagements (``<owner home>/Skills/<name>/``) — the scoping
:mod:`methodology` already uses for knowledge packs. A workspace skill shadows a
reusable one of the same name.

Every save freezes a version identified by the hash of its files and keeps a
copy under ``.versions/<hash>/``, so whatever a skill produced can always be read
back against the exact instructions that produced it.

A skill the agent writes (S6) is a **draft** until a person accepts it: the
agent drafts ``SKILL.md`` and the schema (``by_run``), may run the draft on a
sample, and a person accepts it — by saving it, adjusted or as it stands, or
by :func:`accept`, which can take one of its outputs as ``example.json``.
Acceptance records the version accepted, so a skill changed since reads so
(``sign_off`` reads it as the sixth act). The agent never accepts, and never
writes over a skill a person has accepted; it drafts only in the workspace.

What a skill may *read* is not declared here as a permission: its inputs reach a
model only through the declared ``skills.single`` context preset, whose
privacy is fixed in code, so a skill cannot widen its own access.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from . import artifact_provenance, sandbox
from .document_analysis import AnalysisConflict
from .skill_schema import SCHEMA_KEYWORDS, check_schema, validate_against
from .workspaces import (
    Workspace,
    WorkspaceError,
    _editor_id,
    replace_with_retry,
    slugify,
    workspace_write_lock,
    write_json_atomic,
)

SKILLS_DIRNAME = "Skills"
SKILL_FILE = "SKILL.md"
SCHEMA_FILE = "schema.json"
SCRIPT_FILE = "script.py"
EXAMPLE_FILE = "example.json"
META_FILE = "skill.json"
VERSIONS_DIRNAME = ".versions"

SCOPES = ("workspace", "reusable")
MODES = ("single", "script", "over_notes")
INPUT_KINDS = ("document", "table", "artifact")
#: What an ``over_notes`` skill may ask of a document's section notes: the
#: fields the document pipeline's map step writes for every section. A skill
#: that needs a field the notes lack widens the note schema, once, for every
#: reader — it does not read the pages itself.
NOTE_FIELDS = (
    "purpose", "requirements", "defined_terms", "roles",
    "cross_references", "exceptions", "governance", "notes",
)

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}$")
VERSION_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
MAX_DESCRIPTION = 600
MAX_INSTRUCTIONS = 16_000
MAX_SCHEMA = 8_000
MAX_SCRIPT = 20_000
MAX_EXAMPLE = 20_000
MAX_INPUTS = 8
MAX_INPUT_ITEMS = 10

_FRONT_MATTER = re.compile(r"\A---\s*\n(.*?)\n---\s*(?:\n|\Z)(.*)\Z", re.DOTALL)


class SkillError(WorkspaceError):
    """A skill definition that cannot be saved or run, said in the author's terms."""


class SkillConflict(SkillError, AnalysisConflict):
    """The skill moved since the person read it (served as 409)."""


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# --------------------------------------------------------------------------- #
# Locations
# --------------------------------------------------------------------------- #
def _scope_root(workspace: Workspace, scope: str) -> Path:
    if scope == "workspace":
        return workspace.root / SKILLS_DIRNAME
    if scope == "reusable":
        # Reusable across this auditor's engagements, not across the server:
        # the same reasoning, and the same home, as reusable knowledge packs.
        from . import registry

        return registry.user_home(workspace.owner_id) / SKILLS_DIRNAME
    raise SkillError("A skill's scope is workspace or reusable.")


def reusable_root(workspace: Workspace) -> Path:
    """Where this auditor's reusable skills live, outside any workspace."""
    return _scope_root(workspace, "reusable")


def _folder(workspace: Workspace, scope: str, name: str) -> Path:
    if not NAME_RE.match(str(name or "")):
        raise SkillError(
            "A skill name is 2–63 lower-case letters, digits and hyphens, "
            "starting with a letter or digit."
        )
    root = _scope_root(workspace, scope).resolve()
    folder = (root / name).resolve()
    if not folder.is_relative_to(root):
        raise SkillError("Unsafe skill reference.")
    return folder


# --------------------------------------------------------------------------- #
# Parsing and validation
# --------------------------------------------------------------------------- #
def parse_skill_md(text: str) -> tuple[dict, str]:
    """Split ``SKILL.md`` into its front matter and its instructions."""

    match = _FRONT_MATTER.match(str(text or "").lstrip("﻿"))
    if not match:
        raise SkillError(
            "SKILL.md must open with front matter between two '---' lines."
        )
    try:
        front = yaml.safe_load(match.group(1)) or {}
    except yaml.YAMLError as error:
        raise SkillError(f"SKILL.md front matter is not valid YAML: {error}") from error
    if not isinstance(front, dict):
        raise SkillError("SKILL.md front matter must be a mapping of keys to values.")
    return front, match.group(2).strip()


def _inputs(value: object) -> list[dict]:
    if value in (None, ""):
        return []
    if not isinstance(value, list):
        raise SkillError("'inputs' must be a list.")
    if len(value) > MAX_INPUTS:
        raise SkillError(f"A skill declares at most {MAX_INPUTS} inputs.")
    inputs: list[dict] = []
    seen: set[str] = set()
    for index, raw in enumerate(value, start=1):
        if not isinstance(raw, dict):
            raise SkillError(f"input {index} must be a mapping.")
        name = str(raw.get("name") or "").strip()
        if not re.match(r"^[a-z][a-z0-9_]{0,40}$", name):
            raise SkillError(
                f"input {index} needs a name of lower-case letters, digits and underscores."
            )
        if name in seen:
            raise SkillError(f"input '{name}' is declared twice.")
        seen.add(name)
        kind = str(raw.get("kind") or "").strip()
        if kind not in INPUT_KINDS:
            raise SkillError(
                f"input '{name}' has kind '{kind}'; use one of {', '.join(INPUT_KINDS)}."
            )
        raw_max = raw.get("max", 1)
        if isinstance(raw_max, bool) or not isinstance(raw_max, int):
            raise SkillError(f"input '{name}' has a max that is not an integer.")
        maximum = raw_max
        if not 1 <= maximum <= MAX_INPUT_ITEMS:
            raise SkillError(f"input '{name}' max must be between 1 and {MAX_INPUT_ITEMS}.")
        inputs.append(
            {
                "name": name,
                "kind": kind,
                "required": bool(raw.get("required", True)),
                "max": maximum,
                "description": str(raw.get("description") or "").strip()[:300],
            }
        )
    return inputs


def validate_definition(
    skill_md: str,
    *,
    schema: object = None,
    script: str | None = None,
    example: object = None,
) -> dict:
    """Normalize one skill definition, or raise what is wrong with it.

    Returns the definition as everything downstream reads it: front matter
    resolved, instructions, schema, script and example, and the version hash.
    """

    text = str(skill_md or "")
    front, instructions = parse_skill_md(text)
    name = str(front.get("name") or "").strip()
    if not NAME_RE.match(name):
        raise SkillError(
            "'name' is required: 2–63 lower-case letters, digits and hyphens."
        )
    description = str(front.get("description") or "").strip()
    if not description:
        raise SkillError(
            "'description' is required: it is what a request is matched against."
        )
    if len(description) > MAX_DESCRIPTION:
        raise SkillError(f"'description' is longer than {MAX_DESCRIPTION} characters.")
    mode = str(front.get("mode") or "single").strip()
    if mode not in MODES:
        raise SkillError(f"'mode' must be one of {', '.join(MODES)}.")
    output_kind = slugify(str(front.get("output_kind") or "generic")).replace("-", "_") or "generic"
    inputs = _inputs(front.get("inputs"))
    if len(instructions) > MAX_INSTRUCTIONS:
        raise SkillError(f"The instructions are longer than {MAX_INSTRUCTIONS} characters.")
    note_fields = _note_fields(front.get("note_fields"), mode)

    normalized_schema = None
    if schema not in (None, "", {}):
        normalized_schema = _parse_json(schema, "schema.json")
        if len(json.dumps(normalized_schema)) > MAX_SCHEMA:
            raise SkillError(f"schema.json is longer than {MAX_SCHEMA} characters.")
        problems = check_schema(normalized_schema)
        if problems:
            raise SkillError("schema.json: " + "; ".join(problems))
        if normalized_schema.get("type") != "object":
            raise SkillError("schema.json must describe an object at its top level.")

    code = str(script or "").strip() or None
    if mode in ("single", "over_notes"):
        label = "A single-mode" if mode == "single" else "An over_notes"
        if not instructions:
            raise SkillError(f"{label} skill needs instructions below its front matter.")
        if normalized_schema is None:
            raise SkillError(f"{label} skill needs schema.json for its answer.")
        if code:
            raise SkillError(f"{label} skill does not run a script.")
    if mode == "over_notes":
        if not inputs or any(item["kind"] != "document" for item in inputs):
            raise SkillError("An over_notes skill reads documents only, and must declare one.")
    if mode == "script":
        if not code:
            raise SkillError("A script-mode skill needs script.py.")
        if len(code) > MAX_SCRIPT:
            raise SkillError(f"script.py is longer than {MAX_SCRIPT} characters.")
        if any(item["kind"] != "table" for item in inputs):
            raise SkillError("A script-mode skill reads tables only.")
        try:
            sandbox.validate(code)
        except sandbox.SandboxError as error:
            raise SkillError(f"script.py: {error}") from error

    normalized_example = None
    if example not in (None, "", {}):
        normalized_example = _parse_json(example, "example.json")
        if len(json.dumps(normalized_example)) > MAX_EXAMPLE:
            raise SkillError(f"example.json is longer than {MAX_EXAMPLE} characters.")
        expected = normalized_example.get("output")
        if normalized_schema is not None and expected is not None:
            problems = validate_against(expected, normalized_schema)
            if problems:
                raise SkillError(
                    "example.json's output does not match schema.json: "
                    + "; ".join(problems[:6])
                )

    definition = {
        "name": name,
        "description": description,
        "mode": mode,
        "output_kind": output_kind,
        "inputs": inputs,
        "note_fields": note_fields,
        "instructions": instructions,
        "skill_md": text,
        "schema": normalized_schema,
        "script": code,
        "example": normalized_example,
    }
    definition["version"] = version_of(definition)
    return definition


def _note_fields(value: object, mode: str) -> list[str]:
    if mode != "over_notes":
        if value not in (None, "", []):
            raise SkillError("'note_fields' is read only by an over_notes skill.")
        return []
    if not isinstance(value, list) or not value:
        raise SkillError(
            "An over_notes skill names the section-note fields it reads in "
            f"'note_fields': any of {', '.join(NOTE_FIELDS)}."
        )
    fields = [str(item or "").strip() for item in value]
    unknown = [field for field in fields if field not in NOTE_FIELDS]
    if unknown:
        raise SkillError(
            f"'note_fields' names {', '.join(unknown)}, which section notes do not "
            f"hold; use any of {', '.join(NOTE_FIELDS)}."
        )
    return list(dict.fromkeys(fields))


def version_of(definition: dict) -> str:
    """The content identity of a skill: every file that decides what it does."""

    material = {
        "skill_md": definition.get("skill_md") or "",
        "schema": definition.get("schema"),
        "script": definition.get("script"),
        "example": definition.get("example"),
    }
    encoded = json.dumps(material, sort_keys=True, separators=(",", ":"), default=str)
    return f"sha256:{hashlib.sha256(encoded.encode('utf-8')).hexdigest()}"


def _parse_json(value: object, label: str) -> dict:
    if isinstance(value, dict):
        return json.loads(json.dumps(value))
    try:
        parsed = json.loads(str(value))
    except json.JSONDecodeError as error:
        raise SkillError(f"{label} is not valid JSON: {error}") from error
    if not isinstance(parsed, dict):
        raise SkillError(f"{label} must be a JSON object.")
    return parsed


# --------------------------------------------------------------------------- #
# The store
# --------------------------------------------------------------------------- #
def _scope_lock(workspace: Workspace, scope: str):
    target = workspace.root if scope == "workspace" else _scope_root(workspace, scope)
    return workspace_write_lock(target)


def _write_text_atomic(path: Path, text: str) -> None:
    """Replace a text file via a new inode so checkpoint hardlinks stay intact."""

    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex[:6]}.tmp")
    temporary.write_text(text, encoding="utf-8")
    replace_with_retry(temporary, path)


def _write_files(folder: Path, definition: dict) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    _write_text_atomic(folder / SKILL_FILE, definition["skill_md"])
    for filename, value in (
        (SCHEMA_FILE, definition.get("schema")),
        (EXAMPLE_FILE, definition.get("example")),
    ):
        path = folder / filename
        if value is None:
            path.unlink(missing_ok=True)
        else:
            write_json_atomic(path, value)
    script = folder / SCRIPT_FILE
    if definition.get("script"):
        _write_text_atomic(script, definition["script"])
    else:
        script.unlink(missing_ok=True)


def _version_dirname(version: str) -> str:
    text = str(version or "")
    if not VERSION_RE.fullmatch(text):
        raise SkillError(f"Invalid skill version '{text}'.")
    return text.split(":", 1)[1][:16]


def save_skill(
    workspace: Workspace,
    *,
    skill_md: str,
    schema: object = None,
    script: str | None = None,
    example: object = None,
    scope: str = "workspace",
    by_run: dict | None = None,
) -> dict:
    """Validate and store a skill, freezing the version it saves.

    Saving the same files again is a no-op that returns the stored record; a
    change adds a version and keeps every earlier one readable.

    ``by_run`` (``{"run_id", "action"}``) is the agent drafting: the skill is
    saved as a draft, only in the workspace, and never over a skill a person
    has accepted. Without it the saver is a person, and their save accepts
    the version saved — a draft they leave as it stands included.
    """

    if scope not in SCOPES:
        raise SkillError("A skill's scope is workspace or reusable.")
    definition = validate_definition(skill_md, schema=schema, script=script, example=example)
    if by_run is not None:
        if scope != "workspace":
            raise SkillError("The agent drafts a skill in the workspace; a person makes it reusable.")
        _refuse_accepted(workspace, definition["name"])
    folder = _folder(workspace, scope, definition["name"])
    meta_path = folder / META_FILE
    with _scope_lock(workspace, scope):
        prior = _read_meta(meta_path)
        if prior and prior.get("version") == definition["version"]:
            if by_run is None and prior.get("draft"):
                return summary(_write_meta(meta_path, _accepted(prior)))
            return summary(prior)
        _write_files(folder, definition)
        _write_files(folder / VERSIONS_DIRNAME / _version_dirname(definition["version"]), definition)
        now = utcnow()
        versions = [
            *list((prior or {}).get("versions") or []),
            {"version": definition["version"], "saved_at": now},
        ]
        meta = {
            "name": definition["name"],
            "scope": scope,
            "description": definition["description"],
            "mode": definition["mode"],
            "output_kind": definition["output_kind"],
            "inputs": definition["inputs"],
            "note_fields": definition["note_fields"],
            "version": definition["version"],
            "versions": versions,
            "created": (prior or {}).get("created") or now,
            "updated": now,
        }
        if by_run is not None:
            run_id, action = by_run.get("run_id"), by_run.get("action")
            meta["provenance"] = (
                artifact_provenance.edited_by_run(prior, run_id=run_id, action=action)
                if prior
                else artifact_provenance.authored_by_run(run_id=run_id, action=action)
            )
            meta["draft"] = {"run_id": str(run_id) if run_id else None, "at": now}
        else:
            meta["provenance"] = (
                artifact_provenance.edited_by_person(prior, user_id=_editor_id())
                if prior
                else artifact_provenance.authored_by_person(user_id=_editor_id())
            )
            meta = _accepted(meta)
        return summary(_write_meta(meta_path, meta))


def _accepted(meta: dict) -> dict:
    """The record with its current version accepted by the person saving."""

    accepted = {key: value for key, value in meta.items() if key != "draft"}
    accepted["accepted"] = {
        "user_id": _editor_id() or None,
        "at": utcnow(),
        "version": meta.get("version"),
    }
    return accepted


def _write_meta(path: Path, meta: dict) -> dict:
    write_json_atomic(path, meta)
    return meta


def _refuse_accepted(workspace: Workspace, name: str) -> None:
    for scope in SCOPES:
        meta = _read_meta(_folder(workspace, scope, name) / META_FILE)
        if meta is not None and not meta.get("draft"):
            raise SkillError(
                f"'{name}' is a skill a person has accepted ({scope}); the agent "
                "does not write over it. Draft the change under another name, or "
                "tell the auditor what to change."
            )


def status(meta: dict) -> str:
    """``draft`` while the agent's version awaits a person, else ``accepted``.

    A skill a person saved before acceptance was recorded is accepted: their
    save was the act.
    """

    return "draft" if meta.get("draft") else "accepted"


def accept(
    workspace: Workspace,
    name: str,
    *,
    version: str | None = None,
    example_file: str | None = None,
) -> dict:
    """A person accepts a skill as it now reads (step 4 of S6).

    With ``version`` — the one they read — only if it is still current. With
    ``example_file``, one of the skill's own outputs becomes its
    ``example.json`` (the inputs it was run on and the answer accepted),
    which is a new version, saved and accepted as the person's.
    """

    from . import free_files

    definition = load_skill(workspace, name)
    scope = definition["scope"]
    if version and version != definition["version"]:
        raise SkillConflict(
            f"Skill '{name}' changed since you read it; read it again before accepting it."
        )
    if not example_file:
        folder = _folder(workspace, scope, name)
        with _scope_lock(workspace, scope):
            meta = _read_meta(folder / META_FILE) or {}
            return summary(_write_meta(folder / META_FILE, _accepted(meta)))
    record = free_files.get(workspace, example_file)
    made_by = dict(record.get("skill") or {})
    if made_by.get("name") != name:
        raise SkillError(f"File '{example_file}' is not an output of the '{name}' skill.")
    example = {
        "inputs": list(record.get("input_refs") or []),
        "output": record.get("content"),
        "from_version": made_by.get("version"),
        "file_id": example_file,
    }
    if len(json.dumps(example, default=str)) > MAX_EXAMPLE:
        raise SkillError(
            f"That output is longer than an example may be ({MAX_EXAMPLE:,} characters); "
            "accept the skill without it, or choose a smaller output."
        )
    return save_skill(
        workspace,
        skill_md=definition["skill_md"],
        schema=definition["schema"],
        script=definition["script"],
        example=example,
        scope=scope,
    )



def _read_meta(path: Path) -> dict | None:
    if not path.is_file():
        return None
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) else None


def summary(meta: dict) -> dict:
    """What a listing shows of a skill: everything but its files."""

    return {
        key: meta.get(key)
        for key in (
            "name", "scope", "description", "mode", "output_kind", "inputs",
            "note_fields", "version", "created", "updated", "provenance",
            "draft", "accepted",
        )
    } | {"versions": len(meta.get("versions") or []), "status": status(meta)}


def list_skills(workspace: Workspace) -> list[dict]:
    """Every skill this workspace can run, workspace ones shadowing reusable."""

    found: dict[str, dict] = {}
    for scope in ("reusable", "workspace"):
        root = _scope_root(workspace, scope)
        if not root.is_dir():
            continue
        for meta_path in sorted(root.glob(f"*/{META_FILE}")):
            meta = _read_meta(meta_path)
            if meta and NAME_RE.match(str(meta.get("name") or "")):
                found[str(meta["name"])] = summary(meta)
    return [found[name] for name in sorted(found)]


def load_skill(
    workspace: Workspace,
    name: str,
    *,
    scope: str | None = None,
    version: str | None = None,
) -> dict:
    """One skill's full definition, re-validated from its files.

    Without a scope, the workspace skill wins over a reusable one. Without a
    version, the current one; with one, the frozen copy of that version.
    """

    version_dir = _version_dirname(version) if version else None
    scopes = [scope] if scope else ["workspace", "reusable"]
    found_any = False
    for candidate in scopes:
        folder = _folder(workspace, candidate, name)
        meta = _read_meta(folder / META_FILE)
        if meta is None:
            continue
        found_any = True
        source = folder
        if version and version != meta.get("version"):
            versions_root = (folder / VERSIONS_DIRNAME).resolve()
            source = (versions_root / str(version_dir)).resolve()
            if not source.is_relative_to(versions_root) or not (source / SKILL_FILE).is_file():
                continue
        try:
            skill_text = (source / SKILL_FILE).read_text(encoding="utf-8")
            schema_value = _read_optional_json(source / SCHEMA_FILE)
            script_value = _read_optional_text(source / SCRIPT_FILE)
            example_value = _read_optional_json(source / EXAMPLE_FILE)
        except (OSError, json.JSONDecodeError) as error:
            raise SkillError(f"Skill '{name}' files could not be read: {error}") from error
        definition = validate_definition(
            skill_text,
            schema=schema_value,
            script=script_value,
            example=example_value,
        )
        if version and definition["version"] != version:
            raise SkillError(f"Skill '{name}' version {version} does not match its files.")
        return {**definition, "scope": candidate, "meta": summary(meta)}
    if version and found_any:
        raise SkillError(f"Skill '{name}' has no version {version}.")
    raise SkillError(f"No skill named '{name}'.")


def _read_optional_json(path: Path) -> Any:
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def _read_optional_text(path: Path) -> str | None:
    return path.read_text(encoding="utf-8") if path.is_file() else None


def remove_skill(workspace: Workspace, name: str, *, scope: str = "workspace") -> None:
    """Remove a skill and its versions. What it produced keeps its record."""

    folder = _folder(workspace, scope, name)
    with _scope_lock(workspace, scope):
        if not (folder / META_FILE).is_file():
            raise SkillError(f"No {scope} skill named '{name}'.")
        shutil.rmtree(folder)


__all__ = [
    "INPUT_KINDS",
    "MODES",
    "NOTE_FIELDS",
    "SCHEMA_KEYWORDS",
    "SCOPES",
    "SkillConflict",
    "SkillError",
    "accept",
    "check_schema",
    "list_skills",
    "load_skill",
    "parse_skill_md",
    "remove_skill",
    "reusable_root",
    "save_skill",
    "status",
    "summary",
    "validate_against",
    "validate_definition",
    "version_of",
]
