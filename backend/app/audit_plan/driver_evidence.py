"""What a top-down driver the model writes must stand on.

A driver is an argument that something outside the bank changed. The model
writes them two ways: the steering loop's ``add_top_down_driver`` /
``update_top_down_driver`` actions (after web research), and the
``risk.revised`` worker (from attached documents). Both are held to the same
two rules here; a person editing a driver on the page is not.

1. **A driver cites evidence.** At least one workspace document or one page
   fetched in this process — and the assistant's own research note does not
   count on its own, since it is the model's summary rather than the
   publication. FM Audit's first macro run committed a driver whose assessment
   said it had no evidence, citing nothing.
2. **A figure names its source and appears in it.** Every number in an
   indicator's ``prior`` / ``current`` must be found in the text of the
   indicator's ``source`` — a cited document's extracted text or a fetched
   page's whole text. A change the model computed (``+150 bps``) belongs in the
   ``note``, where it is not checked; the values it was computed from are.

The check is numeric (``figures.numbers_in``): ``280.5`` matches ``280.50``.
"""

from __future__ import annotations

from typing import Any, Iterable

from .. import documents, web_research
from ..workspaces import Workspace, WorkspaceError
from .figures import numbers_in

#: The note ``save_research_note`` stamps on the document it writes, which is
#: how a research note is told from a publication.
RESEARCH_NOTE_MARK = "External research brief saved by assistant"

def is_research_note(doc: dict) -> bool:
    return str(doc.get("note") or "").strip() == RESEARCH_NOTE_MARK


def _document_text(workspace: Workspace, doc_id: str) -> str:
    try:
        pages = documents.preview(workspace, doc_id, None).get("pages") or []
    except WorkspaceError:
        return ""
    return "\n".join(str(page.get("text") or "") for page in pages)


def _urls(external_sources: Iterable[Any]) -> list[str]:
    out = []
    for item in external_sources or []:
        url = str((item.get("url") if isinstance(item, dict) else item) or "").strip()
        if url:
            out.append(url)
    return out


def check(
    workspace: Workspace,
    driver: dict,
    *,
    require_citation: bool = True,
    prior_urls: Iterable[str] = (),
) -> None:
    """Raise ``WorkspaceError`` saying what the driver lacks, or return.

    ``driver`` is the driver as it will be stored (sources, external_sources,
    indicators). ``prior_urls`` are external sources it already carried, which
    need not have been fetched in this process.
    """

    docs = {str(d.get("id")): d for d in workspace.documents}
    sources = [str(s) for s in driver.get("sources") or [] if str(s) in docs]
    urls = _urls(driver.get("external_sources") or [])
    known_urls = set(prior_urls)
    problems: list[str] = []

    unfetched = [url for url in urls if url not in known_urls and web_research.fetched_text(url) is None]
    if unfetched:
        problems.append(
            "external_sources must be pages you fetched with fetch_webpage in this request; "
            f"not fetched: {', '.join(unfetched)}. A search result's snippet is not a source."
        )
    publications = [s for s in sources if not is_research_note(docs[s])] + urls
    if require_citation and not publications:
        problems.append(
            "a top-down driver must cite the evidence it stands on: at least one workspace "
            "document (other than the research note) in sources, or one fetched page in "
            "external_sources. If nothing could be verified, tell the auditor instead of adding a driver."
        )

    texts: dict[str, str | None] = {}

    def text_for(ref: str) -> str | None:
        if ref not in texts:
            if ref in docs:
                texts[ref] = None if is_research_note(docs[ref]) else _document_text(workspace, ref)
            else:
                texts[ref] = web_research.fetched_text(ref)
        return texts[ref]

    for index, indicator in enumerate(driver.get("indicators") or []):
        if not isinstance(indicator, dict):
            continue
        label = str(indicator.get("metric") or f"indicators[{index}]")
        figures = numbers_in(f"{indicator.get('prior') or ''} {indicator.get('current') or ''}")
        if not figures:
            continue
        source = str(indicator.get("source") or "").strip()
        if not source:
            problems.append(
                f"indicator '{label}' states figures but names no source: set its source to the "
                "document id or fetched URL the figures are read from."
            )
            continue
        if source not in sources and source not in urls:
            problems.append(f"indicator '{label}' cites '{source}', which is not among the driver's sources or external_sources.")
            continue
        if source in docs and is_research_note(docs[source]):
            problems.append(
                f"indicator '{label}' cites the research note; cite the publication the figures come from."
            )
            continue
        text = text_for(source)
        if text is None:
            problems.append(
                f"indicator '{label}' cites '{source}', whose text is not available here; fetch it "
                "with fetch_webpage in this request before citing figures from it."
            )
            continue
        stated = set(numbers_in(text))
        missing = sorted({f for f in figures if f not in stated})
        if missing:
            shown = ", ".join(f"{m:g}" for m in missing)
            problems.append(
                f"indicator '{label}': {shown} not found in '{source}'. Prior and current hold "
                "figures as the source states them; a change you computed goes in the note."
            )

    if problems:
        raise WorkspaceError("The driver was not saved: " + " ".join(problems))


#: The note on a document archived from the web: ``Fetched from <url> on <time>``.
FETCHED_PREFIX = "Fetched from "


def _archive_name(url: str, title: str, suffix: str) -> str:
    from urllib.parse import unquote, urlsplit

    from ..workspaces import slugify

    stem = unquote(urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1])
    stem = stem.rsplit(".", 1)[0] if "." in stem else stem
    base = slugify(stem or title or "web-source")[:80] or "web-source"
    return f"{base}{suffix}"


def archive(workspace: Workspace, external_sources: Iterable[Any]) -> list[str]:
    """Save each cited page fetched in this process as a workspace document.

    A page a driver cites is evidence, and a website changes or drops it: the
    document keeps what was read. A PDF is kept as its own file; a webpage as
    the Markdown it was read as, headed by its address and retrieval time. A
    URL already archived is not saved twice. Returns the documents' ids, in
    the order cited.
    """

    ids: list[str] = []
    for item in external_sources or []:
        url = str((item.get("url") if isinstance(item, dict) else item) or "").strip()
        title = str(item.get("title") or "").strip() if isinstance(item, dict) else ""
        page = web_research.fetched_page(url) if url else None
        if page is None:
            continue
        existing = next(
            (d for d in workspace.documents if str(d.get("note") or "").startswith(f"{FETCHED_PREFIX}{url} ")),
            None,
        )
        if existing is None:
            note = f"{FETCHED_PREFIX}{url} on {page.get('retrieved_at') or ''}".strip()
            if page.get("pdf"):
                name, content = _archive_name(url, title, ".pdf"), bytes(page["pdf"])
            else:
                header = f"# {title or url}\n\nSource: <{url}>  \nRetrieved: {page.get('retrieved_at') or ''}\n\n"
                name, content = _archive_name(url, title, ".md"), (header + str(page.get("text") or "")).encode("utf-8")
            taken = {str(d.get("source") or "") for d in workspace.documents}
            stem, dot, ext = name.rpartition(".")
            counter = 2
            while name in taken:
                name = f"{stem}-{counter}.{ext}"
                counter += 1
            existing = documents.add_document(workspace, name, content, note=note)
            if title:
                existing = documents.update_document(workspace, existing["id"], {"title": title})
            try:
                from .. import document_search

                document_search.enqueue_indexing(workspace, [existing["id"]], reason="web_source")
            except Exception:  # noqa: BLE001 - search indexing is best effort
                pass
        if str(existing["id"]) not in ids:
            ids.append(str(existing["id"]))
    return ids
