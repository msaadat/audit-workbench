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


__all__ = ["document_coverage", "page_ranges", "supplied_page"]
