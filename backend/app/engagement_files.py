"""The engagement's files: one way to list, address and assess any work product.

Framework step 4a, the generic file layer. A *file* is what an auditor would
recognise, review and sign off — the memorandum, the risk and control matrix,
the findings register, a document, a skill's output. Every artifact kind says
how it joins (:data:`artifact_kinds.FILE_MODES`):

- ``native`` kinds are stored as files: the ``Files`` collection
  (:mod:`free_files`), where skill outputs land.
- ``projected`` kinds keep their own storage, and this module presents it as
  files without moving anything on disk. A ``bundle`` kind is one file holding
  all its records (``rcm.default``); an ``item`` kind is one file per record
  (``document.<id>``, ``table.<name>``).
- ``member`` kinds sit inside another kind's file: the RCM file is the cycle,
  its rulesets and its rows together; a document test's items sit in the
  document tests file.
- ``internal`` kinds are machinery and are no file.

A file is addressed as ``file:<id>``: a native file by its own id
(``FILE-…``), a projected one as ``<kind>.<instance>``. Projected files are
derived from the artifact index's entries, so they cost no read of their own
and can never disagree with what the index lists. A projected bundle file's
currency is its members': current when they are, stale when any is.

Which instance a record belongs to is the one place a kind with several files
per engagement differs: an index entry names it (``file_instance``), and
without one a record is in its kind's ``default`` file. The RCM is the one
bundle kind with several (``rcm_files``).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping

from . import artifact_currency, artifact_kinds, projection_cache
from .workspaces import Workspace, WorkspaceError

DEFAULT_INSTANCE = "default"
FILE_KIND = "file"
#: How many members a file's read returns before saying how many it left out.
MAX_LISTED_MEMBERS = 200

#: Records that belong to a file their kind alone does not say. The planning
#: object holds three things: the memorandum and the planning context are files
#: of their own, and the cycle is part of the RCM file.
_PLANNING_FILES = {
    "apm": ("planning.apm", "planning", "Audit planning memorandum"),
    "context": ("planning.context", "planning", "Planning context"),
    "cycle": (f"rcm.{DEFAULT_INSTANCE}", "rcm", None),
}


def _sha1(value: object) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha1(encoded.encode("utf-8")).hexdigest()


def is_projected_id(file_id: str) -> bool:
    """A projected file's id is ``<kind>.<instance>``; a native one is not."""

    kind, separator, _ = str(file_id).partition(".")
    return bool(separator) and artifact_kinds.is_registered(kind) and kind != FILE_KIND


def _bundle_title(kind: str) -> str:
    declared = artifact_kinds.get(kind)
    return declared.bundle_label or declared.label


def file_of(
    kind: str,
    item_id: str,
    title: str = "",
    *,
    instance: str = "",
    instance_title: str = "",
) -> tuple[str, str, str] | None:
    """The projected file one record belongs to: ``(file id, kind, title)``.

    ``None`` for a native file's own record (it *is* the file) and for an
    internal kind's record (no file holds it). ``instance`` names the file of
    a bundle kind with several (a row's matrix, ``rcm.<MTX-id>``); none is the
    kind's default.
    """

    if kind == "planning":
        file_id, file_kind, file_title = _PLANNING_FILES.get(str(item_id), (None, None, None))
        if file_id is None:
            return None
        return file_id, file_kind, file_title or _bundle_title(file_kind)
    mode = artifact_kinds.file_mode(kind)
    if mode.mode in ("native", "internal"):
        return None
    if mode.mode == "member":
        holder = str(mode.of)
        holder_mode = artifact_kinds.file_mode(holder)
        if holder_mode.grain == "item":
            # A member of a per-record file belongs to the record it hangs
            # from: a document's analysis to that document's file.
            parent_id = str(item_id).split(":", 1)[0]
            return f"{holder}.{parent_id}", holder, parent_id
        if instance and instance != DEFAULT_INSTANCE:
            # A member of one of several files of its holder: another
            # matrix's rules, in that matrix's file (framework 4f).
            return f"{holder}.{instance}", holder, str(instance_title or instance)
        return f"{holder}.{DEFAULT_INSTANCE}", holder, _bundle_title(holder)
    if mode.grain == "item":
        return f"{kind}.{item_id}", kind, str(title or item_id)
    if instance and instance != DEFAULT_INSTANCE:
        return f"{kind}.{instance}", kind, str(instance_title or instance)
    return f"{kind}.{DEFAULT_INSTANCE}", kind, _bundle_title(kind)


def _extra_members(workspace: Workspace) -> list[tuple[str, str, str]]:
    """Members the index lists no entry for: ``(member ref, file id, title)``.

    The index lists the planning object once, as the memorandum. The context
    and the cycle are files' contents all the same, and so is the cycle of
    every other matrix, in that matrix's file (framework 4f).
    """

    from . import rcm_files

    planning = workspace.planning or {}
    extra: list[tuple[str, str, str]] = []
    if any(str(value).strip() for value in dict(planning.get("context") or {}).values() if isinstance(value, str)):
        extra.append(("planning:context", "planning.context", _PLANNING_FILES["context"][2]))
    if planning.get("cycle"):
        extra.append(("planning:cycle", f"rcm.{DEFAULT_INSTANCE}", _bundle_title("rcm")))
    for record in workspace.rcm_files:
        if (record.get("content") or {}).get("cycle"):
            extra.append(
                (
                    rcm_files.cycle_ref(record["id"]),
                    rcm_files.file_id(record["id"]),
                    str(record.get("title") or record["id"]),
                )
            )
    return extra


def project(workspace: Workspace, entries: Iterable[Mapping]) -> list[dict]:
    """The projected files over the index's entries, in first-seen order.

    Each carries its members' refs and a ``sha1`` over their content hashes,
    so a file's revision moves exactly when one of its records does.
    """

    files: dict[str, dict] = {}
    member_sha: dict[str, dict[str, str]] = {}

    def add(file_id: str, file_kind: str, title: str, ref: str, sha1: str, updated: object) -> None:
        file = files.get(file_id)
        if file is None:
            mode = artifact_kinds.file_mode(file_kind)
            file = files[file_id] = {
                "id": file_id,
                "ref": f"file:{file_id}",
                "kind": file_kind,
                "title": title,
                "mode": mode.mode,
                "grain": mode.grain,
                "viewer": artifact_kinds.get(file_kind).viewer,
                "members": [],
                "updated": None,
            }
            member_sha[file_id] = {}
        file["members"].append(ref)
        member_sha[file_id][ref] = sha1
        if updated and str(updated) > str(file["updated"] or ""):
            file["updated"] = str(updated)

    for entry in entries:
        kind = str(entry.get("kind") or "")
        if kind == FILE_KIND:
            continue
        owner = file_of(
            kind,
            str(entry.get("id") or ""),
            str(entry.get("title") or ""),
            instance=str(entry.get("file_instance") or ""),
            instance_title=str(entry.get("file_title") or ""),
        )
        if owner is None:
            continue
        add(*owner, str(entry["ref"]), str(entry.get("sha1") or ""), entry.get("updated"))
    extra = _extra_members(workspace)
    if extra:
        from .artifact_hashes import parent_hashes

        hashes = parent_hashes(workspace, [ref for ref, _, _ in extra])
        for ref, file_id, title in extra:
            kind = file_id.split(".", 1)[0]
            add(file_id, kind, title, ref, hashes[ref], None)
    for file_id, file in files.items():
        file["member_count"] = len(file["members"])
        file["sha1"] = _sha1(sorted(member_sha[file_id].items()))
    return list(files.values())


def list_files(workspace: Workspace) -> list[dict]:
    """Every file of the engagement: native and projected, from one index."""

    from .agent import artifact_index

    index = artifact_index.build(workspace)
    native = [
        {
            "id": entry["id"],
            "ref": entry["ref"],
            "kind": FILE_KIND,
            "title": entry["title"],
            "mode": "native",
            "grain": "item",
            "viewer": artifact_kinds.get(FILE_KIND).viewer,
            "members": [],
            "member_count": 0,
            "updated": entry.get("updated"),
            "sha1": entry.get("sha1"),
        }
        for entry in index["entries"]
        if entry["kind"] == FILE_KIND and not is_projected_id(entry["id"])
    ]
    projected = [
        entry["file"]
        for entry in index["entries"]
        if entry["kind"] == FILE_KIND and is_projected_id(entry["id"])
    ]
    return [*projected, *native]


def get_file(workspace: Workspace, file_id: str) -> dict:
    """One file: a projected file's members, or a native file's record."""

    from . import sign_off

    for file in list_files(workspace):
        if file["id"] == file_id:
            # Who has signed it off and whether it changed since (1e): a
            # native file's own, or a projected file's records counted.
            signed = sign_off.of(workspace, f"file:{file_id}")
            if file["mode"] == "native":
                from . import free_files

                return {**file, "record": free_files.get(workspace, file_id), "sign_off": signed}
            from .agent import artifact_index

            listed = file["members"][:MAX_LISTED_MEMBERS]
            # What a reader is shown for each record: its title and status
            # from the index, so the generic viewer names records, not refs.
            entries = {
                entry["ref"]: entry for entry in artifact_index.build(workspace)["entries"]
            }
            return {
                **file,
                "members": listed,
                "member_entries": [
                    {
                        "ref": ref,
                        "kind": ref.split(":", 1)[0],
                        "title": str((entries.get(ref) or {}).get("title") or ref),
                        "status": (entries.get(ref) or {}).get("status"),
                    }
                    for ref in listed
                ],
                "members_withheld": max(0, len(file["members"]) - MAX_LISTED_MEMBERS),
                "sign_off": signed,
            }
    raise WorkspaceError(f"File '{file_id}' not found.")


def tree(workspace: Workspace) -> dict:
    """The folder view (framework 1g): every file, in the folder its kind
    declares (``artifact_kinds.FOLDERS``).

    A bundle is one item — the matrix, the findings register — never its
    records. A document split into the vouchers it bundles (segmentation) is
    one item holding them as ``children``. Native files sit in the folder they
    are stored in (``Working files`` for what a person or the agent wrote,
    ``Skill outputs`` for what a skill filed). Every item carries its viewer
    (a frontend destination, or none for the generic viewer) and the state of
    its sign-off, so the view shows what awaits a person without opening
    anything.
    """

    return projection_cache.cached_for_workspace(
        workspace, "files_tree", lambda current: _tree(current)
    )


def _tree(workspace: Workspace) -> dict:

    from . import finding_consolidation, free_files, requirement_registers, sign_off

    files = list_files(workspace)
    order = list(artifact_kinds.FILE_MODES)
    native = {str(item.get("id")): item for item in workspace.files}
    parents = {
        str(item.get("id")): str(item.get("parent_id") or "")
        for item in workspace.documents
    }
    register_items: dict[str, int] = {}
    try:
        register_items = {
            str(entry["id"]): int(entry.get("items") or 0)
            for entry in requirement_registers.registers(workspace)
        }
    except Exception:
        register_items = {}
    active_findings = sum(
        1 for entry in workspace.findings if not finding_consolidation.is_absorbed(entry)
    )

    def item_count_of(file: Mapping) -> int | None:
        """Human-facing count for the binder rail, excluding companion members
        (cycles, rulesets, doc-test items, consolidations, absorbed findings)."""
        kind = str(file.get("kind") or "")
        members = file.get("members") or ()
        if kind == "rcm":
            return sum(1 for ref in members if str(ref).startswith("rcm:"))
        if kind == "doctest":
            return sum(1 for ref in members if str(ref).startswith("doctest:"))
        if kind == "datatest":
            return sum(1 for ref in members if str(ref).startswith("datatest:"))
        if kind == "finding":
            return active_findings
        if kind == "requirement_register":
            reg_id = str(file.get("id") or "").partition(".")[2]
            return register_items.get(reg_id)
        return None

    def node(file: Mapping) -> dict:
        if file["mode"] == "native":
            signed = sign_off.of(workspace, f"file:{file['id']}")["state"]
        else:
            signed = sign_off.file_summary(workspace, file["id"], list(file["members"]))["state"]
        item = {
            key: file.get(key)
            for key in ("id", "ref", "kind", "title", "mode", "grain", "viewer", "member_count", "updated")
        }
        counted = item_count_of(file)
        if counted is not None:
            item["item_count"] = counted
        item["sign_off"] = signed
        # The one file the index lists before anything is written: the
        # planning record always projects a memorandum, so a brief alone would
        # read as one. Said here, so a reader of the tree need not open it.
        item["empty"] = file["id"] == "planning.apm" and not str(
            (workspace.planning or {}).get("apm_markdown") or ""
        ).strip()
        if file["mode"] == "native":
            record = native.get(str(file["id"])) or {}
            item["content_type"] = record.get("content_type")
            item["output_kind"] = record.get("output_kind")
        return item

    by_folder: dict[str, list[dict]] = {key: [] for key, _label in artifact_kinds.FOLDERS}
    documents: dict[str, dict] = {}
    for file in sorted(
        files,
        key=lambda value: (order.index(value["kind"]), str(value.get("title") or "").lower()),
    ):
        folder = artifact_kinds.file_mode(file["kind"]).folder
        item = node(file)
        if file["kind"] == "document":
            documents[file["id"].split(".", 1)[1]] = item
        by_folder[folder].append(item)

    # A segment hangs from the pack it was cut from, when that pack is listed.
    nested: set[str] = set()
    for document_id, item in documents.items():
        parent = documents.get(parents.get(document_id, ""))
        if parent is not None and parent is not item:
            parent.setdefault("children", []).append(item)
            nested.add(item["id"])
    by_folder["inputs"] = [item for item in by_folder["inputs"] if item["id"] not in nested]

    folders = []
    for key, label in artifact_kinds.FOLDERS:
        items = by_folder[key]
        folder: dict = {"id": key, "label": label, "items": items, "folders": []}
        if key == "files":
            folder["path"] = ""
            folder["items"] = []
            folder["folders"] = _person_folders(workspace, items, native)
        folder["count"] = len(items)
        folders.append(folder)
    return {"folders": folders, "count": len(files)}


def _person_folders(workspace: Workspace, items: list[dict], native: Mapping) -> list[dict]:
    """The folders under Files, nested: each with its ``path``, and
    ``editable`` unless it is (or holds) a folder new files land in."""

    from . import free_files

    nodes: dict[str, dict] = {}
    for path in free_files.folders(workspace):
        nodes[path.lower()] = {
            "id": f"files/{path}",
            "label": path.rsplit("/", 1)[-1],
            "path": path,
            "editable": not any(
                default.lower() == path.lower() or default.lower().startswith(path.lower() + "/")
                for default in free_files.DEFAULT_FOLDERS
            ),
            "items": [],
            "folders": [],
        }
    for item in items:
        record = native.get(str(item["id"])) or {}
        nodes[free_files.folder_of(record).lower()]["items"].append(item)
    top: list[dict] = []
    for key, node in nodes.items():
        parent = key.rsplit("/", 1)[0] if "/" in key else None
        (nodes[parent]["folders"] if parent else top).append(node)

    def count(node: dict) -> int:
        node["count"] = len(node["items"]) + sum(count(child) for child in node["folders"])
        return node["count"]

    for node in top:
        count(node)
    return top


def members(workspace: Workspace, file_id: str) -> list[str]:
    """The member refs of a projected file, or ``[]`` when there is none."""

    for file in list_files(workspace):
        if file["id"] == file_id and file["mode"] != "native":
            return list(file["members"])
    return []


def currency(
    workspace: Workspace,
    file: Mapping,
    entries_by_ref: Mapping[str, Mapping],
    *,
    memo: dict[str, str] | None = None,
) -> dict:
    """A projected file's currency, from its members' stamped parents.

    ``stale`` when any member's parents moved, naming those members;
    ``current`` when stamped members are all current; ``unstamped`` when no
    member records any parent. The shared ``memo`` hashes each parent once
    across every member.
    """

    memo = memo if memo is not None else {}
    stale: list[str] = []
    stamped = 0
    for ref in file.get("members") or []:
        entry = entries_by_ref.get(ref) or {}
        parents = (entry.get("provenance") or {}).get("derived_from") or {}
        state = artifact_currency.assess_parents(workspace, parents, memo=memo)
        if state["state"] == "stale":
            stale.append(ref)
        if state["state"] != "unstamped":
            stamped += 1
    if stale:
        return {"state": "stale", "stale_members": stale[:20], "stale_count": len(stale)}
    return {"state": "current" if stamped else "unstamped", "stale_members": [], "stale_count": 0}


__all__ = [
    "DEFAULT_INSTANCE",
    "FILE_KIND",
    "currency",
    "file_of",
    "get_file",
    "is_projected_id",
    "list_files",
    "members",
    "project",
]
