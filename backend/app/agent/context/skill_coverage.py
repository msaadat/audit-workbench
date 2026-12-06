"""What a skill run was given of each document it named: pure helpers.

Kept apart from :mod:`skill_scope`, which builds candidates from a workspace,
because the ``skills.single`` worker reads these too and a worker may not reach
a workspace (``test_agent_final_boundaries``).
"""

from __future__ import annotations

from collections.abc import Iterable


def page_ranges(pages: Iterable[int]) -> str:
    """``[1, 2, 3, 7, 9, 10]`` as ``"1-3, 7, 9-10"``."""

    spans: list[list[int]] = []
    for page in sorted(set(int(p) for p in pages)):
        if spans and page == spans[-1][1] + 1:
            spans[-1][1] = page
        else:
            spans.append([page, page])
    return ", ".join(str(a) if a == b else f"{a}-{b}" for a, b in spans)


def supplied_page(source_ref: str) -> tuple[str, int] | None:
    """``document:<id>:page:<n>`` as ``(id, n)``; anything else as ``None``."""

    head, sep, page = str(source_ref).rpartition(":page:")
    if not sep or not head.startswith("document:") or not page.isdigit():
        return None
    return head[len("document:"):], int(page)


def document_coverage(
    documents: Iterable[dict], supplied: Iterable[tuple[str, int]]
) -> list[dict]:
    """Per document, how many held pages a run was actually given.

    A run over part of a document is legitimate; a run over part of a document
    that reads as the whole is not. ``pages_withheld`` names the pages the
    budget left out so the output can say what it does not cover.
    """

    got: dict[str, set[int]] = {}
    for document_id, page in supplied:
        got.setdefault(str(document_id), set()).add(int(page))
    coverage: list[dict] = []
    for document in documents:
        held = [int(page) for page in document.get("pages") or []]
        seen = got.get(str(document["id"]), set())
        withheld = [page for page in held if page not in seen]
        coverage.append(
            {
                "document_id": str(document["id"]),
                "title": str(document.get("title") or document["id"]),
                "pages_held": len(held),
                "pages_supplied": len(held) - len(withheld),
                "pages_withheld": page_ranges(withheld),
                "complete": not withheld,
            }
        )
    return coverage


def supplied_section(source_ref: str) -> tuple[str, str] | None:
    """``document:<id>:section:<n>`` as ``(id, "s<n>")``; anything else as ``None``."""

    head, sep, number = str(source_ref).rpartition(":section:")
    if not sep or not head.startswith("document:") or not number.isdigit():
        return None
    return head[len("document:"):], f"s{int(number)}"


def notes_coverage(document: dict, supplied: Iterable[str]) -> dict:
    """What of one document's section notes an ``over_notes`` run was given.

    ``document`` holds the sections with something in the fields the skill
    reads (``sections``: ``[{"section": "s3", "pages": [2, 3]}]``). A section
    with nothing in those fields is not held: it has nothing to withhold. A
    page counts as withheld only when no supplied section covers it.
    """

    got = set(supplied)
    sections = [item for item in document.get("sections") or [] if item.get("section")]
    held_pages = {int(page) for item in sections for page in item.get("pages") or []}
    given_pages = {
        int(page)
        for item in sections
        if item["section"] in got
        for page in item.get("pages") or []
    }
    withheld = [item["section"] for item in sections if item["section"] not in got]
    return {
        "document_id": str(document["id"]),
        "title": str(document.get("title") or document["id"]),
        "sections_held": len(sections),
        "sections_supplied": len(sections) - len(withheld),
        "sections_withheld": ", ".join(withheld),
        "pages_held": len(held_pages),
        "pages_supplied": len(given_pages),
        "pages_withheld": page_ranges(held_pages - given_pages),
        "complete": not withheld,
    }


__all__ = [
    "document_coverage",
    "notes_coverage",
    "page_ranges",
    "supplied_page",
    "supplied_section",
]
