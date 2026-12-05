"""The planning memorandum's data-analytics section, taken from the EDA memo.

The memorandum used to have a model restate the memo in its own words: a
paraphrase of a document the engagement already holds, without its exhibits,
and out of date the moment the memo was rewritten. This module puts the memo's
own parts there instead — its lead, what was received, the profile sections
and their exhibits, the findings, the reliance, the implications and what the
data cannot answer — demoted one heading level under ``Data analytics
performed`` and fenced by markers that record which memo they were taken from.

Three readers, three forms:

* the page draws the section as written, exhibits and all;
* a model reads :func:`for_model`, in which the block is a compact digest —
  the memorandum is already longer than some planning budgets, and pasting the
  memo whole would push the risks after it out of every planning turn;
* :func:`state` tells the page whether the memo has moved since, so the
  section is refreshed by asking (:func:`splice`), never behind the auditor.

**Several memos** (framework 4a′: one per scope of tables). With one memo the
section is that memo's block, as it always was. With several, each memo is a
``### <title>`` subsection holding its own block, its sections a level deeper,
in the order given — the engagement-wide memo first. Each block records its own
memo, so :func:`state` is ``current`` only while every memo is the one taken.

Pure: no workspace, no I/O. The callers hold the memos and the memorandum.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence

from . import markdown_sections
from .analysis_memo import flatten_embeds

SECTION = "Data analytics performed"

#: The memo's sections the memorandum reproduces, in the memo's order. Further
#: work is the analysis' own to-do list; the memorandum plans its own.
TAKEN = (
    "Data received and its limitations",
    "Where the value is",
    "How the process runs",
    "People and authority",
    "What the analysis found",
    "How far these results can be relied on",
    "Implications for the plan",
    "What the data cannot answer",
)

_OPEN = re.compile(r"<!--\s*analytics-from-memo:([0-9a-f]+)\s*-->")
_CLOSE = "<!-- /analytics-from-memo -->"
_BLOCK = re.compile(r"<!--\s*analytics-from-memo:([0-9a-f]+)\s*-->.*?<!--\s*/analytics-from-memo\s*-->", re.DOTALL)
_FENCE = re.compile(r"^(```|~~~)")
_HEADING = re.compile(r"^(#{1,6})(\s+.*)$")

#: The digest a model reads in the block's place is capped, so a long memo can
#: never crowd the memorandum's own risks out of a planning budget.
MAX_DIGEST_CHARACTERS = 6_000


def memo_sha(memo_markdown: str) -> str:
    """The memo's identity as the section records it."""
    return hashlib.sha1(str(memo_markdown or "").strip().encode("utf-8")).hexdigest()[:12]


def _memo_sections(memo_markdown: str) -> tuple[str, dict[str, str]]:
    """The memo's lead and its ``##`` sections by heading."""
    lead_lines: list[str] = []
    sections: dict[str, list[str]] = {}
    current: list[str] | None = None
    fenced = False
    for line in str(memo_markdown or "").splitlines():
        if _FENCE.match(line.strip()):
            fenced = not fenced
        if not fenced and line.startswith("## "):
            current = sections.setdefault(line[3:].strip(), [])
            continue
        (lead_lines if current is None else current).append(line)
    return "\n".join(lead_lines).strip(), {key: "\n".join(value).strip() for key, value in sections.items()}


def _demoted(body: str, by: int) -> str:
    """Every heading outside a fence, ``by`` levels deeper."""
    out: list[str] = []
    fenced = False
    for line in body.splitlines():
        if _FENCE.match(line.strip()):
            fenced = not fenced
        match = None if fenced else _HEADING.match(line)
        out.append(f"{'#' * min(6, len(match.group(1)) + by)}{match.group(2)}" if match else line)
    return "\n".join(out)


def transclusion(memo_markdown: str, *, level: int = 3) -> str:
    """One memo's block, between its markers; its sections at ``level``."""
    lead, sections = _memo_sections(memo_markdown)
    parts = [f"<!-- analytics-from-memo:{memo_sha(memo_markdown)} -->"]
    if lead:
        parts.append(lead)
    for heading in TAKEN:
        body = sections.get(heading)
        if body:
            parts.append(f"{'#' * level} {heading}\n\n{_demoted(body, level - 2)}")
    parts.append(_CLOSE)
    return "\n\n".join(parts)


Memos = str | Sequence[tuple[str, str]]


def _written(memos: Memos) -> list[tuple[str, str]]:
    """``(title, markdown)`` of every memo with prose, in the order given."""
    if isinstance(memos, str):
        memos = [("", memos)]
    return [(str(title or ""), str(text)) for title, text in memos if str(text or "").strip()]


def section_body(memos: Memos) -> str:
    """The section's body: one memo's block, or a titled block per memo."""
    written = _written(memos)
    if len(written) == 1:
        return transclusion(written[0][1])
    return "\n\n".join(
        f"### {title or 'EDA memo'}\n\n{transclusion(text, level=4)}" for title, text in written
    )


def splice(apm_markdown: str, memos: Memos) -> str:
    """The memorandum with its analytics section taken from these memos.

    ``memos`` is one memo's Markdown, or ``(title, markdown)`` for each. A
    memorandum without the section is returned unchanged: the template
    declares it, and a memorandum that dropped it is the auditor's to restore.
    """
    if not _written(memos):
        return apm_markdown
    try:
        return markdown_sections.replace_bodies(apm_markdown, {SECTION: section_body(memos)})
    except ValueError:
        return apm_markdown


def state(apm_markdown: str, memos: Memos) -> str:
    """``none`` (the section is written prose), ``current``, ``stale`` or
    ``orphaned`` (no memo is left to have taken it from)."""
    taken = _OPEN.findall(str(apm_markdown or ""))
    if not taken:
        return "none"
    written = _written(memos)
    if not written:
        return "orphaned"
    return "current" if taken == [memo_sha(text) for _title, text in written] else "stale"


def _digest(block: str, titles: dict[str, str] | None) -> str:
    """What a model reads in the block's place: the argument, not the exhibits."""
    inner = _OPEN.sub("", block).replace(_CLOSE, "")
    lines = flatten_embeds(inner, titles).splitlines()
    # The memo's sections are the block's shallowest headings: ``###`` for one
    # memo, ``####`` under a memo's own title when there are several.
    levels = [
        len(match.group(1))
        for line in lines
        if (match := _HEADING.match(line.strip())) and match.group(2).strip() in TAKEN
    ]
    marker = "#" * (min(levels) if levels else 3) + " "
    finding_marker = "#" + marker.strip()
    out: list[str] = []
    section = ""
    paragraph_taken = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith(marker):
            section = stripped[len(marker):].strip()
            paragraph_taken = False
            continue
        if not stripped or stripped.startswith("|") or stripped.startswith("_See analysis"):
            if not stripped and out and out[-1] != "":
                out.append("")
            continue
        if section == "":
            out.append(stripped)  # the memo's lead, whole
        elif section == "What the analysis found":
            if stripped.startswith(finding_marker) and not stripped.startswith(finding_marker + "#"):
                out.append(f"- Finding: {stripped.lstrip('#').strip()}")
        elif section in ("Implications for the plan", "What the data cannot answer"):
            if not paragraph_taken:
                out.append(f"{section}:")
                paragraph_taken = True
            out.append(stripped)
        elif not paragraph_taken:
            # One paragraph of each descriptive section: what it says the data is.
            out.append(f"{section}: {stripped}")
            paragraph_taken = True
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()
    if len(text) > MAX_DIGEST_CHARACTERS:
        text = text[: MAX_DIGEST_CHARACTERS - 1].rsplit("\n", 1)[0] + "\n…"
    return (
        "_This section reproduces the engagement's analysis memo, with its exhibits, "
        "on the page. In summary:_\n\n" + text
    )


#: A memo's block with the ``###`` subsection title it sits under, when several.
_TITLED_BLOCK = re.compile(
    r"(?:^###[ \t][^\n]*\n\s*)?<!--\s*analytics-from-memo:([0-9a-f]+)\s*-->.*?<!--\s*/analytics-from-memo\s*-->",
    re.DOTALL | re.MULTILINE,
)

#: What a reader narrowed to some memos reads where none of them was taken.
NO_MEMO_IN_SCOPE = "_No analysis memo covers the data this matrix is drafted from._"


def for_model(
    apm_markdown: str,
    titles: dict[str, str] | None = None,
    *,
    keep: Sequence[str] | None = None,
) -> str:
    """The memorandum as a model should read it: the memo block as its digest.

    ``keep`` narrows the section to the memos with these identities
    (:func:`memo_sha`), for a reader drafting a matrix that covers part of the
    engagement (framework 4f, slice 3); the others' blocks, and their titles,
    are left out. ``None`` keeps every memo.
    """
    text = str(apm_markdown or "")
    if not _OPEN.search(text):
        return text
    if keep is not None:
        kept = set(keep)
        state = {"taken": 0}

        def narrowed(match: re.Match) -> str:
            if match.group(1) in kept:
                state["taken"] += 1
                return match.group(0)
            return ""

        text = re.sub(r"\n{3,}", "\n\n", _TITLED_BLOCK.sub(narrowed, text))
        if not state["taken"]:
            try:
                text = markdown_sections.replace_bodies(text, {SECTION: NO_MEMO_IN_SCOPE})
            except ValueError:
                pass
            return text
    return _BLOCK.sub(lambda match: _digest(match.group(0), titles), text)


__all__ = [
    "MAX_DIGEST_CHARACTERS",
    "NO_MEMO_IN_SCOPE",
    "SECTION",
    "TAKEN",
    "for_model",
    "memo_sha",
    "section_body",
    "splice",
    "state",
    "transclusion",
]
