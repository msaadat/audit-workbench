"""Actions that put a file into Documents, offered in every workspace kind.

``save_to_documents`` was the audit plan's ``save_research_note``: the
steering loop wrote its macro research there so a driver could cite it. An
audit's loop had no way to keep what it read at all, so asked to place a
circular and its annexes in Documents it found all three and saved none. It
now saves three things, in either kind:

- a Markdown note the model writes (``title``, ``content``) — its own summary,
  marked so it is never mistaken for the publication (``driver_evidence``
  refuses one as a driver's only evidence);
- pages it fetched with ``fetch_webpage`` in this process (``urls``), each
  kept as the file it was read as: a PDF as itself, a webpage as the Markdown
  it was read as, headed by its address and retrieval time. Only a fetched
  page can be saved, so nothing lands in Documents the loop did not read, and
  a URL already saved is not saved again;
- files an MCP connector's tool returned (``mcp_files``): an embedded file as
  its bytes, a file link downloaded with that server's own credentials and
  only from its own address (``mcp_connectors.file_content``), and a
  document's text the result carried as Markdown headed by where it came
  from. Only what a tool returned in this process can be saved, and its
  address is saved once.
"""

from __future__ import annotations

import mimetypes
from pathlib import Path

from ..audit_plan import driver_evidence
from ..workspaces import Workspace, WorkspaceError
from .. import documents, mcp_connectors, web_research

WORKSPACE_KINDS = ("audit", "audit_plan")
#: How a document saved from an MCP result says where it came from, and how a
#: second save of the same address finds the first.
MCP_PREFIX = "From MCP server "
_MIME_SUFFIXES = {
    "application/pdf": ".pdf",
    "text/markdown": ".md",
    "text/plain": ".txt",
    "text/html": ".html",
    "text/csv": ".csv",
}


def _receipt(action: dict, *, refs: list[str], result: dict) -> dict:
    return {
        "action_id": action["id"],
        "action_type": action["type"],
        "result": result,
        "result_refs": refs,
    }


def _note_filename(workspace: Workspace, title: str, raw_name: str) -> tuple[str, bool]:
    """The note's file name, and whether it replaces an earlier note.

    A note replaces only an earlier research note of the same name: in an audit
    an uploaded document of that name is evidence, and is never written over.
    """
    from ..workspaces import slugify

    if raw_name:
        name = raw_name if raw_name.lower().endswith(".md") else f"{raw_name}.md"
    else:
        name = f"{slugify(title)[:64] or 'research-note'}.md"
    existing = documents.document_by_source(workspace, name)
    if existing is None or driver_evidence.is_research_note(existing):
        return name, existing is not None
    taken = {str(d.get("source") or "") for d in workspace.documents}
    stem = name[: -len(".md")]
    counter = 2
    while f"{stem}-{counter}.md" in taken:
        counter += 1
    return f"{stem}-{counter}.md", False


def _save_note(workspace: Workspace, title: str, content: str, raw_name: str) -> dict:
    from .. import document_search

    name, replace = _note_filename(workspace, title, raw_name)
    body = content if content.lstrip().startswith("#") else f"# {title}\n\n{content}\n"
    doc = documents.add_document(
        workspace,
        name,
        body.encode("utf-8"),
        category="",
        note=driver_evidence.RESEARCH_NOTE_MARK,
        replace=replace,
    )
    # The file is named from a slug; the document list shows the note's own title.
    doc = documents.update_document(workspace, doc["id"], {"title": title})
    try:
        document_search.enqueue_indexing(workspace, [doc["id"]], reason="research_note")
    except Exception:  # noqa: BLE001 - search indexing is best effort
        pass
    return doc


def _mcp_note(entry: dict) -> str:
    return f"{MCP_PREFIX}{entry['server']}: {entry['uri']} on {entry.get('retrieved_at') or ''}".strip()


def _saved_from_mcp(workspace: Workspace, entry: dict) -> dict | None:
    prefix = f"{MCP_PREFIX}{entry['server']}: {entry['uri']} "
    return next((d for d in workspace.documents if str(d.get("note") or "").startswith(prefix)), None)


def _unique_name(workspace: Workspace, name: str) -> str:
    taken = {str(d.get("source") or "").casefold() for d in workspace.documents}
    if name.casefold() not in taken:
        return name
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    counter = 2
    while f"{stem}-{counter}{'.' + ext if ext else ''}".casefold() in taken:
        counter += 1
    return f"{stem}-{counter}{'.' + ext if ext else ''}"


def _mcp_filename(file: dict, title: str) -> str:
    from ..workspaces import slugify

    if file["is_text"]:
        return f"{slugify(title or file.get('name') or 'mcp-document')[:80] or 'mcp-document'}.md"
    name = Path(str(file.get("name") or "")).name or Path(file["uri"].split("?", 1)[0]).name
    suffix = Path(name).suffix.lower()
    if suffix not in documents.DOCUMENT_SUFFIXES:
        mime = str(file.get("mime_type") or "").split(";", 1)[0].strip().lower()
        guessed = _MIME_SUFFIXES.get(mime) or mimetypes.guess_extension(mime) or ""
        stem = slugify(Path(name).stem or title or "mcp-file")[:80] or "mcp-file"
        name = f"{stem}{guessed}"
    if Path(name).suffix.lower() not in documents.DOCUMENT_SUFFIXES:
        raise WorkspaceError(
            f"'{file['uri']}' is a {file.get('mime_type') or 'file of unknown type'}, which Documents does not hold."
        )
    return name


def _mcp_markdown(file: dict, title: str) -> bytes:
    lines = [f"# {title or file.get('name') or 'Document'}", ""]
    lines.append(f"Source: {file['server']} (MCP), {file['tool']}  ")
    if file.get("source_url"):
        lines.append(f"Published at: <{file['source_url']}>  ")
    lines.append(f"Retrieved: {file.get('retrieved_at') or ''}")
    lines += ["", file["content"].decode("utf-8").strip(), ""]
    return "\n".join(lines).encode("utf-8")


def _save_mcp_files(workspace: Workspace, items: list[dict]) -> list[dict]:
    """Save every item, or nothing if one cannot be read: each is fetched first."""
    from .. import document_search

    pending: list[tuple[dict, dict | None, dict | None]] = []
    for item in items:
        entry = mcp_connectors.kept_file(item["uri"])
        existing = _saved_from_mcp(workspace, entry) if entry else None
        file = None if existing else mcp_connectors.file_content(item["uri"])
        pending.append((item, existing, file))
    saved: list[dict] = []
    for item, existing, file in pending:
        if file is None:  # this address is already in Documents
            doc = existing
        else:
            title = item["title"] or str(file.get("title") or "")
            name = _unique_name(workspace, _mcp_filename(file, title))
            content = _mcp_markdown(file, title) if file["is_text"] else file["content"]
            doc = documents.add_document(workspace, name, content, note=_mcp_note(file))
            if title:
                doc = documents.update_document(workspace, doc["id"], {"title": title})
            try:
                document_search.enqueue_indexing(workspace, [doc["id"]], reason="mcp_file")
            except Exception:  # noqa: BLE001 - search indexing is best effort
                pass
        saved.append({"document_id": doc["id"], "title": doc.get("title"), "source": doc.get("source"), "kind": "mcp"})
    return saved


def _url_items(raw: object) -> list[dict]:
    items: list[dict] = []
    for entry in raw if isinstance(raw, list) else []:
        if isinstance(entry, dict):
            url = str(entry.get("url") or "").strip()
            title = str(entry.get("title") or "").strip()
        else:
            url, title = str(entry or "").strip(), ""
        if url and all(item["url"] != url for item in items):
            items.append({"url": url, "title": title})
    return items


def _exec_save_to_documents(workspace: Workspace, action: dict, _run: dict) -> dict:
    args = dict(action.get("args") or {})
    title = str(args.get("title") or "").strip()
    content = str(args.get("content") or args.get("markdown") or "").strip()
    urls = _url_items(args.get("urls"))
    mcp_items = _mcp_items(args.get("mcp_files"))
    if not content and not urls and not mcp_items:
        raise WorkspaceError(
            "Give content to save a note, urls of pages you fetched, or mcp_files an MCP tool returned."
        )
    if content and not title:
        raise WorkspaceError("Research note title is required.")
    unfetched = [item["url"] for item in urls if web_research.fetched_page(item["url"]) is None]
    if unfetched:
        raise WorkspaceError(
            "Only a page fetched with fetch_webpage can be saved, and these were not: "
            + ", ".join(unfetched)
            + ". Fetch each first (a PDF link is fetched the same way), then save it."
        )
    unreturned = [item["uri"] for item in mcp_items if mcp_connectors.kept_file(item["uri"]) is None]
    if unreturned:
        raise WorkspaceError(
            "Only a file an MCP tool returned can be saved from mcp_files, and these were not "
            "(or not recently): " + ", ".join(unreturned) + ". Call the tool that gives the file first."
        )

    saved: list[dict] = []
    if mcp_items:
        saved.extend(_save_mcp_files(workspace, mcp_items))
    if urls:
        for doc_id in driver_evidence.archive(workspace, urls):
            doc = next((d for d in workspace.documents if str(d.get("id")) == doc_id), {})
            saved.append({"document_id": doc_id, "title": doc.get("title"), "source": doc.get("source"), "kind": "fetched"})
    if content:
        doc = _save_note(workspace, title, content, str(args.get("filename") or "").strip())
        saved.append({"document_id": doc["id"], "title": doc.get("title") or title, "source": doc.get("source"), "kind": "note"})

    ids = [item["document_id"] for item in saved]
    note = f"Saved to Documents: {', '.join(ids)}."
    if getattr(workspace, "kind", "audit") == "audit_plan":
        note += (
            " Cite them in add_top_down_driver(sources=[...]) or pass document:<id> to "
            "risk.revised; a research note alone is not a driver's evidence."
        )
    result: dict = {"documents": saved, "note": note}
    if len(saved) == 1:
        result.update(document_id=ids[0], title=saved[0]["title"], source=saved[0]["source"])
    return _receipt(action, refs=[f"document:{doc_id}" for doc_id in ids], result=result)


def _mcp_items(raw: object) -> list[dict]:
    items: list[dict] = []
    for entry in raw if isinstance(raw, list) else []:
        if isinstance(entry, dict):
            uri = str(entry.get("uri") or entry.get("url") or "").strip()
            title = str(entry.get("title") or "").strip()
        else:
            uri, title = str(entry or "").strip(), ""
        if uri and all(item["uri"] != uri for item in items):
            items.append({"uri": uri, "title": title})
    return items


def _reconcile_save(workspace: Workspace, action: dict) -> str:
    """Committed once everything asked for is in Documents; else run it again.

    Running again is safe: a fetched URL already saved is found, not saved
    twice, and a note replaces only the note of its own name.
    """
    args = action.get("args") or {}
    notes = {str(d.get("note") or "") for d in workspace.documents}
    for item in _url_items(args.get("urls")):
        prefix = f"{driver_evidence.FETCHED_PREFIX}{item['url']} "
        if not any(n.startswith(prefix) for n in notes):
            return "retry"
    for item in _mcp_items(args.get("mcp_files")):
        if not any(n.startswith(MCP_PREFIX) and f": {item['uri']} " in n for n in notes):
            return "retry"
    title = str(args.get("title") or "").strip()
    if str(args.get("content") or args.get("markdown") or "").strip():
        if not any(
            driver_evidence.is_research_note(d) and str(d.get("title") or "") == title
            for d in workspace.documents
        ):
            return "retry"
    return "committed"


def register_all(registry) -> None:
    from .actions import ActionDefinition

    registry.register(
        ActionDefinition(
            type="save_to_documents",
            version=1,
            description=(
                "Save to workspace Documents: files an MCP connector tool returned (mcp_files: "
                "[{uri, title}] from that result's files) — prefer these when a connector has "
                "the document; pages and PDFs you fetched with fetch_webpage (urls: [url] or "
                "[{url, title}]), each kept as the file it was read as; and/or a dated Markdown "
                "research note you write (title, content, with source URLs). Only what a tool "
                "returned or you fetched can be saved."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "content": {"type": "string"},
                    "filename": {"type": "string"},
                    "urls": {"type": "array"},
                    "mcp_files": {"type": "array"},
                },
            },
            output_schema={"type": "object"},
            target_kinds=(),
            risk="create",
            model_usage="none",
            failure_policy="stop_dependents",
            executor=_exec_save_to_documents,
            reconciler=_reconcile_save,
            workspace_kinds=WORKSPACE_KINDS,
            requires_approval=False,
        )
    )
