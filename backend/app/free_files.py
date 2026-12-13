"""Free files: work products of no built-in kind.

File model step 1f, built only as far as skills need it (framework slices
S2–S3). A free file is one record of ``workspace.files`` — revisioned,
hydrated and checkpointed like every artifact. Since framework 4a′ it is
stored natively: a row in the workspace database's ``files`` table and its
content at a readable path under ``Files/Working files/`` (see
``workspaces._NATIVE_STORES``). The
record holds:

- ``title`` and ``output_kind``, the kind its producer says it is
  (``generic`` unless named);
- ``content`` and ``content_type``: ``json`` for a model's validated answer,
  ``table`` for a script's result frame, ``markdown`` for a file the agent or a
  person writes (framework 6c), stored as a ``.md`` under ``Files/Working
  files/``;
- ``skill`` (name, scope, version) and ``input_refs`` when a skill produced it;
- ``provenance``, the file model's block;
- ``sign_off``, when a person has signed it off: who, when, and the hash of
  the content they signed.

**A file is a draft until a person signs it off** (6c). The state is derived,
never stored: no sign-off is ``draft``; a sign-off whose hash is the content's
is ``signed_off``; one whose hash is not is ``changed_since_sign_off`` — the
content moved after the person read it, whoever moved it. A run can write and
revise a file and never sign one off. The sign-off is an annotation about the
file, not part of it, so it is outside the material projection: signing off
never makes what was derived from the file read as stale.

A table's rows stay on the machine like every other table's: a free file is a
local artifact, and it reaches a model only through the ``record`` view its
kind declares. A result frame larger than :data:`MAX_TABLE_ROWS` keeps its
leading rows and says how many it withheld, for the reason ``rows_withheld``
exists everywhere else — a truncated table must never read as the whole.

**Folders** (the full folder UI, step 7). All free files start in
``Working files`` by default. Choosing a different folder sets ``folder``
to a path such as ``Follow-ups/Sales`` and moves the content file there.
Neither ``folder`` nor ``path`` contributes to the material hash, so a move
preserves sign-off and the currency of derived work. The manifest keeps
user-created folders in ``workspace.file_folders`` even when empty. The
default folder cannot be renamed or removed. A person can create a Markdown
file or upload Markdown, plain text or JSON in any folder. Data and source
documents go through intake.

Binary content (an xlsx, a docx) is the rest of 1f, and is not here yet.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections.abc import Mapping
from datetime import datetime, timezone

import polars as pl

from . import artifact_provenance
from .explore import frame_payload
from .workspaces import _NATIVE_STORES, _UNSAFE_NAME, Workspace, WorkspaceError, _editor_id, working_folder_path

CONTENT_TYPES = ("json", "table", "markdown")
#: The content types a run or a person may write and revise as text. A skill's
#: JSON answer is validated against its schema and a table is a frame's
#: result: neither is rewritten by hand.
TEXT_TYPES = ("markdown",)
REVIEW_STATES = ("draft", "signed_off", "changed_since_sign_off")
MAX_TITLE = 200
MAX_JSON_CHARACTERS = 1_000_000
MAX_TABLE_ROWS = 10_000


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_file_id() -> str:
    return f"FILE-{uuid.uuid4().hex[:10].upper()}"


def table_content(frame: pl.DataFrame) -> dict:
    """A result frame as stored content, capped by both row count and size."""

    payload = frame_payload(frame, MAX_TABLE_ROWS)
    rows = payload["rows"]
    result = {
        **payload,
        "row_count": frame.height,
        "rows_withheld": max(0, frame.height - len(rows)),
    }
    if len(json.dumps(result, default=str)) <= MAX_JSON_CHARACTERS:
        return result
    # Wide tables can cross MAX_JSON_CHARACTERS well before MAX_TABLE_ROWS;
    # keep the longest leading prefix that fits and report the rest honestly.
    lo, hi = 0, len(rows)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        candidate = {
            **payload,
            "rows": rows[:mid],
            "row_count": frame.height,
            "rows_withheld": frame.height - mid,
        }
        if len(json.dumps(candidate, default=str)) <= MAX_JSON_CHARACTERS:
            lo = mid
        else:
            hi = mid - 1
    return {
        **payload,
        "rows": rows[:lo],
        "row_count": frame.height,
        "rows_withheld": frame.height - lo,
    }


def content_sha1(record: Mapping) -> str:
    """The hash of what the file says: a text file's text, as
    ``markdown_artifacts`` reports it to an editor, else its JSON."""

    content = record.get("content")
    if record.get("content_type") in TEXT_TYPES:
        encoded = str(content or "")
    else:
        encoded = json.dumps(content, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha1(encoded.encode("utf-8")).hexdigest()


def review_state(record: Mapping) -> dict:
    """Draft, signed off, or changed since it was signed off."""

    signed = record.get("sign_off")
    if not isinstance(signed, Mapping) or not signed.get("content_sha1"):
        return {"state": "draft"}
    state = (
        "signed_off"
        if signed.get("content_sha1") == content_sha1(record)
        else "changed_since_sign_off"
    )
    return {
        "state": state,
        "signed_off_by": signed.get("user_id"),
        "signed_off_at": signed.get("at"),
    }


def model_view(record: Mapping) -> dict:
    """One free file as a model may see it: never a table's raw rows."""

    item = dict(record)
    item["review"] = review_state(record)
    item.pop("sign_off", None)
    content = item.get("content")
    if item.get("content_type") == "table" and isinstance(content, Mapping):
        row_count = int(content.get("row_count") or len(content.get("rows") or ()))
        item["content"] = {
            "columns": list(content.get("columns") or []),
            "dtypes": list(content.get("dtypes") or []),
            "row_count": row_count,
            "rows_withheld": row_count,
            "rows_omitted": True,
        }
    return item


def build(
    *,
    title: str,
    content: object,
    content_type: str = "json",
    output_kind: str = "generic",
    skill: Mapping | None = None,
    input_refs: list[str] | None = None,
    coverage: list[Mapping] | None = None,
    provenance: Mapping | None = None,
    file_id: str | None = None,
) -> dict:
    """One validated free-file record, not yet stored."""

    title = str(title or "").strip()[:MAX_TITLE]
    if not title:
        raise WorkspaceError("A file needs a title.")
    if content_type not in CONTENT_TYPES:
        raise WorkspaceError(f"A file's content type is one of {', '.join(CONTENT_TYPES)}.")
    if content_type in TEXT_TYPES and not isinstance(content, str):
        raise WorkspaceError("A Markdown file's content is its text.")
    encoded = json.dumps(content, default=str)
    if len(encoded) > MAX_JSON_CHARACTERS:
        raise WorkspaceError(
            f"The file's content is {len(encoded):,} characters; the limit is "
            f"{MAX_JSON_CHARACTERS:,}."
        )
    now = utcnow()
    return {
        "id": str(file_id or new_file_id()),
        "title": title,
        "output_kind": str(output_kind or "generic"),
        "content_type": content_type,
        "content": json.loads(encoded),
        **({"skill": dict(skill)} if skill else {}),
        "input_refs": [str(ref) for ref in input_refs or []],
        # What of each named document the output was written from. A file
        # made from part of a document must say so wherever it is read: here,
        # in the model view, and on the page.
        **({"coverage": [dict(item) for item in coverage]} if coverage else {}),
        **(
            {"complete": all(bool(item.get("complete")) for item in coverage)}
            if coverage
            else {}
        ),
        "provenance": dict(provenance)
        if provenance
        else artifact_provenance.authored_by_person(user_id=_editor_id()),
        "created": now,
        "updated": now,
    }


def add(workspace: Workspace, record: Mapping) -> dict:
    """Store a built record in the workspace's ``Files`` collection."""

    item = dict(record)
    if any(existing.get("id") == item["id"] for existing in workspace.files):
        raise WorkspaceError(f"File '{item['id']}' already exists.")
    workspace.files.append(item)
    workspace.save()
    return item


def get(workspace: Workspace, file_id: str) -> dict:
    item = next((value for value in workspace.files if value.get("id") == file_id), None)
    if item is None:
        raise WorkspaceError(f"File '{file_id}' not found.")
    return item


def rename(workspace: Workspace, file_id: str, title: str) -> dict:
    item = get(workspace, file_id)
    title = str(title or "").strip()[:MAX_TITLE]
    if not title:
        raise WorkspaceError("A file needs a title.")
    item["provenance"] = artifact_provenance.edited_by_person(item, user_id=_editor_id())
    item["title"] = title
    item["updated"] = utcnow()
    workspace.save()
    return item


def revise(
    workspace: Workspace,
    file_id: str,
    *,
    expected_sha1: str,
    content: str | None = None,
    title: str | None = None,
    provenance: Mapping | None = None,
) -> dict:
    """Replace a text file's content, its title, or both, against the hash of
    the content the writer read. ``provenance`` is the caller's stamp; a
    person's edit is stamped here when none is given."""

    item = get(workspace, file_id)
    if item.get("content_type") not in TEXT_TYPES:
        raise WorkspaceError(
            f"File '{file_id}' is a {item.get('content_type')} output; only a "
            "Markdown file is revised as text."
        )
    if str(expected_sha1 or "") != content_sha1(item):
        raise WorkspaceError(
            "The file changed since it was read. Read it again and revise what "
            "it says now."
        )
    if content is None and title is None:
        raise WorkspaceError("Give the file's new content, its new title, or both.")
    if content is not None:
        if not isinstance(content, str):
            raise WorkspaceError("A Markdown file's content is its text.")
        if len(content) > MAX_JSON_CHARACTERS:
            raise WorkspaceError(
                f"The file's content is {len(content):,} characters; the limit is "
                f"{MAX_JSON_CHARACTERS:,}."
            )
    if title is not None:
        title = str(title or "").strip()[:MAX_TITLE]
        if not title:
            raise WorkspaceError("A file needs a title.")
    item["provenance"] = (
        dict(provenance)
        if provenance
        else artifact_provenance.edited_by_person(item, user_id=_editor_id())
    )
    if content is not None:
        item["content"] = content
    if title is not None:
        item["title"] = title
    item["updated"] = utcnow()
    workspace.save()
    return item


def sign_off(workspace: Workspace, file_id: str) -> dict:
    """A person signs the file off as it now reads. Never a run's to call."""

    item = get(workspace, file_id)
    item["sign_off"] = {
        "by": "person",
        "user_id": _editor_id(),
        "at": utcnow(),
        "content_sha1": content_sha1(item),
    }
    workspace.save()
    return item


def withdraw_sign_off(workspace: Workspace, file_id: str) -> dict:
    item = get(workspace, file_id)
    item.pop("sign_off", None)
    workspace.save()
    return item


def remove(workspace: Workspace, file_id: str) -> None:
    item = get(workspace, file_id)
    workspace.files.remove(item)
    workspace.save()


# ------------------------------------------------------------------ folders
_STORE = _NATIVE_STORES["files"]
#: Where new files land, and so never renamed or removed.
DEFAULT_FOLDER = _STORE.folder
MAX_FOLDER_DEPTH = 4
MAX_FOLDER_NAME = 80
#: What may be uploaded into a folder, by extension. Anything else is data or
#: a document, imported into Inputs.
UPLOAD_TYPES = {".md": "markdown", ".markdown": "markdown", ".txt": "markdown", ".json": "json"}
MAX_UPLOAD_BYTES = MAX_JSON_CHARACTERS * 4


def folder_path(value: object) -> str:
    """A folder path as stored: segments trimmed, each a name a file system
    takes, none hidden, none another store's folder at the top. Refused
    rather than repaired, so the folder a person named is the one they get."""

    segments = [segment.strip() for segment in str(value or "").replace("\\", "/").split("/")]
    segments = [segment for segment in segments if segment]
    if not segments:
        raise WorkspaceError("Name the folder.")
    if len(segments) > MAX_FOLDER_DEPTH:
        raise WorkspaceError(f"A folder is at most {MAX_FOLDER_DEPTH} levels deep.")
    for segment in segments:
        if segment in (".", "..") or segment.startswith("."):
            raise WorkspaceError(f"'{segment}' cannot name a folder.")
        if _UNSAFE_NAME.search(segment) or segment.endswith("."):
            raise WorkspaceError(
                f"'{segment}' cannot name a folder: leave out \\ / : * ? \" < > | and a final dot."
            )
        if len(segment) > MAX_FOLDER_NAME:
            raise WorkspaceError(f"A folder's name is at most {MAX_FOLDER_NAME} characters.")
    reserved = {
        store.folder.lower() for store in _NATIVE_STORES.values() if store is not _STORE
    }
    if segments[0].lower() in reserved:
        raise WorkspaceError(f"'{segments[0]}' is where the app keeps its own files.")
    return working_folder_path("/".join(segments))


def folder_of(record: Mapping) -> str:
    """The folder a free file is in."""

    return _STORE.folder_for(record)


def folders(workspace: Workspace) -> list[str]:
    """Every folder under Files: the default, the ones a person made, and
    each one a file is in, with the folders above them."""

    found: dict[str, str] = {}

    def keep(path: str) -> None:
        parts = path.split("/")
        for depth in range(1, len(parts) + 1):
            prefix = "/".join(parts[:depth])
            found.setdefault(prefix.lower(), prefix)

    keep(DEFAULT_FOLDER)
    for path in workspace.file_folders:
        keep(path)
    for record in workspace.files:
        keep(folder_of(record))
    return sorted(found.values(), key=str.lower)


def _known(workspace: Workspace, path: str) -> str | None:
    """The folder as it is spelled, when one by this name exists."""

    return next((value for value in folders(workspace) if value.lower() == path.lower()), None)


def _within(path: str, folder: str) -> bool:
    return path.lower() == folder.lower() or path.lower().startswith(folder.lower() + "/")


def create_folder(workspace: Workspace, path: object) -> str:
    path = folder_path(path)
    if _known(workspace, path) is not None:
        raise WorkspaceError(f"There is already a folder '{path}'.")
    workspace.file_folders = sorted({*workspace.file_folders, path}, key=str.lower)
    workspace.save()
    return path


def rename_folder(workspace: Workspace, path: object, to: object) -> str:
    """Rename or move a folder a person made, with every file and folder in it."""

    source = _known(workspace, folder_path(path))
    if source is None:
        raise WorkspaceError(f"Folder '{path}' not found.")
    if source == DEFAULT_FOLDER:
        raise WorkspaceError(f"'{source}' is where new files land; it is not renamed.")
    target = folder_path(to)
    if _within(target, source):
        raise WorkspaceError("A folder cannot be moved into itself.")
    if _known(workspace, target) is not None:
        raise WorkspaceError(f"There is already a folder '{target}'.")
    if len(target.split("/")) + max(
        len(value.split("/")) - len(source.split("/")) for value in folders(workspace)
        if _within(value, source)
    ) > MAX_FOLDER_DEPTH:
        raise WorkspaceError(f"A folder is at most {MAX_FOLDER_DEPTH} levels deep.")

    def moved(value: str) -> str:
        return target + value[len(source):]

    for record in workspace.files:
        current = folder_of(record)
        if _within(current, source):
            record["folder"] = moved(current)
    workspace.file_folders = sorted(
        {moved(value) if _within(value, source) else value for value in workspace.file_folders}
        | {target},
        key=str.lower,
    )
    workspace.save()
    return target


def remove_folder(workspace: Workspace, path: object) -> None:
    """Remove an empty folder a person made, and the empty folders in it."""

    folder = _known(workspace, folder_path(path))
    if folder is None:
        raise WorkspaceError(f"Folder '{path}' not found.")
    if folder == DEFAULT_FOLDER:
        raise WorkspaceError(f"'{folder}' is where new files land; it is not removed.")
    held = [record for record in workspace.files if _within(folder_of(record), folder)]
    if held:
        raise WorkspaceError(
            f"'{folder}' holds {len(held)} file{'s' if len(held) != 1 else ''}; "
            "move or delete them first."
        )
    workspace.file_folders = [value for value in workspace.file_folders if not _within(value, folder)]
    workspace.save()


def move(workspace: Workspace, file_id: str, folder: object) -> dict:
    """File a free file in another folder. Its content and hash are unchanged."""

    item = get(workspace, file_id)
    target = _known(workspace, folder_path(folder))
    if target is None:
        raise WorkspaceError(f"Folder '{folder}' not found; create it first.")
    if target == DEFAULT_FOLDER:
        item.pop("folder", None)
    else:
        item["folder"] = target
    workspace.save()
    return item


def _place(workspace: Workspace, record: dict, folder: object) -> dict:
    """A new record filed in ``folder`` (or its default folder when none)."""

    if folder is None or str(folder).strip() == "":
        return record
    target = _known(workspace, folder_path(folder))
    if target is None:
        raise WorkspaceError(f"Folder '{folder}' not found; create it first.")
    if target != DEFAULT_FOLDER:
        record["folder"] = target
    return record


def create(workspace: Workspace, *, title: str, folder: object = None, content: str = "") -> dict:
    """A Markdown file a person writes: a draft until they sign it off."""

    record = build(title=title, content=str(content or ""), content_type="markdown")
    return add(workspace, _place(workspace, record, folder))


def upload(workspace: Workspace, *, filename: str, data: bytes, folder: object = None) -> dict:
    """A Markdown, text or JSON file a person uploads into a folder."""

    name = str(filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    stem, dot, extension = name.rpartition(".")
    content_type = UPLOAD_TYPES.get(f".{extension.lower()}") if dot else None
    if content_type is None:
        raise WorkspaceError(
            f"'{name}' is not Markdown, text or JSON. Import data and documents into "
            "Inputs instead."
        )
    if len(data) > MAX_UPLOAD_BYTES:
        raise WorkspaceError(f"'{name}' is too large to file here.")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise WorkspaceError(f"'{name}' is not UTF-8 text.") from error
    if content_type == "json":
        try:
            content: object = json.loads(text)
        except json.JSONDecodeError as error:
            raise WorkspaceError(f"'{name}' is not valid JSON: {error.msg}.") from error
    else:
        content = text
    record = build(title=stem or name, content=content, content_type=content_type)
    return add(workspace, _place(workspace, record, folder))


def _searchable_text(item: Mapping) -> str:
    content = item.get("content")
    if item.get("content_type") in TEXT_TYPES:
        return str(content or "")
    if item.get("content_type") == "table" and isinstance(content, Mapping):
        lines = [", ".join(str(col) for col in (content.get("columns") or []))]
        for row in content.get("rows") or []:
            if isinstance(row, (list, tuple)):
                lines.append(", ".join("" if value is None else str(value) for value in row))
        return "\n".join(line for line in lines if line)
    if content is None:
        return ""
    return json.dumps(content, ensure_ascii=False, default=str)


def search(workspace: Workspace, query: str) -> dict:
    """One bounded excerpt per matching working file, for the local browser."""
    term = query.strip()
    if not term or len(term) > 256:
        raise WorkspaceError("Enter between 1 and 256 characters to search.")

    pattern = re.compile(re.escape(term), re.IGNORECASE)
    results = []
    for item in workspace.files:
        text = _searchable_text(item)
        match = pattern.search(text)
        if not match:
            continue
        if len(results) == 10:
            return {"results": results, "trimmed": True}
        start, end = max(0, match.start() - 72), match.end() + 100
        snippet = re.sub(r"\s+", " ", text[start:end]).strip()
        results.append({
            "id": item["id"], "title": item["title"], "folder": folder_of(item),
            "excerpt": ("…" if start else "") + snippet + ("…" if end < len(text) else ""),
        })
    return {"results": results, "trimmed": False}


def summary(item: Mapping) -> dict:
    """What a listing shows: everything but the content itself."""

    content = item.get("content")
    size = (
        {"rows": (content or {}).get("row_count")}
        if item.get("content_type") == "table" and isinstance(content, Mapping)
        else {"characters": len(json.dumps(content, default=str))}
    )
    return {
        key: item.get(key)
        for key in (
            "id", "title", "output_kind", "content_type", "skill", "input_refs",
            "provenance", "created", "updated",
        )
    } | size | {"folder": folder_of(item)} | {"review": review_state(item)}


__all__ = [
    "search",
    "CONTENT_TYPES",
    "DEFAULT_FOLDER",
    "MAX_UPLOAD_BYTES",
    "UPLOAD_TYPES",
    "create",
    "create_folder",
    "folder_of",
    "folder_path",
    "folders",
    "move",
    "remove_folder",
    "rename_folder",
    "upload",
    "MAX_TABLE_ROWS",
    "REVIEW_STATES",
    "TEXT_TYPES",
    "add",
    "build",
    "content_sha1",
    "get",
    "model_view",
    "new_file_id",
    "remove",
    "rename",
    "review_state",
    "revise",
    "sign_off",
    "summary",
    "table_content",
    "withdraw_sign_off",
]
