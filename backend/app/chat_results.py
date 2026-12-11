"""What a chat reply shows of the results its turn computed.

A turn computes with ``query_table`` and ``run_python``; its reply names the
results worth showing (``finish``'s ``show_results``), each with the chart
that suits it, and may place one inside its prose with an embed fence:

    ```embed
    result: 175524c0
    ```

The grammar is the EDA memo's (``analysis_memo``), keyed by a result instead
of a saved analysis, and the chart forms are the memo's exhibit forms, drawn
by the same frontend code (``exhibitCharts.ts``). Before the reply is kept,
each result id is rewritten to the chat artifact it became, so the fence
names something the transcript can draw and rerun. Asked for a graph with
none of this, a turn drew bars out of block characters in a code fence.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping

#: The forms a chart may take: Chart.js's three and the memo's exhibit forms.
CHART_FORMS = (
    "table", "bar", "line", "pie",
    "hbar", "lines", "share", "heatmap", "range", "strip", "bridge",
)
#: Spec keys that name one column, and those that name several.
_COLUMN_KEYS = ("x", "row", "flag")
_COLUMNS_KEYS = ("y", "label", "exclude")

EMBED_BLOCK = re.compile(r"^```embed[ \t]*\n(.*?)^```[ \t]*$", re.DOTALL | re.MULTILINE)
_FIELD = re.compile(r"^([a-z_]+)\s*:\s*(.*)$")


def chart_spec(value: object, columns: list[str]) -> dict:
    """A chart the result's own columns can draw, or ``ValueError`` saying why."""

    if not isinstance(value, Mapping):
        raise ValueError("A chart is an object with a type and the columns it draws.")
    kind = str(value.get("type") or "")
    if kind not in CHART_FORMS:
        raise ValueError(f"A chart's type is one of {', '.join(CHART_FORMS)}.")
    spec: dict = {"type": kind}
    known = set(columns)
    for key in _COLUMN_KEYS:
        if value.get(key) in (None, ""):
            continue
        name = str(value[key])
        if name not in known:
            raise ValueError(f"'{name}' is not a column of this result: {', '.join(columns)}.")
        spec[key] = name
    for key in _COLUMNS_KEYS:
        names = value.get(key)
        if names in (None, "", []):
            continue
        names = [str(item) for item in (names if isinstance(names, list) else [names])]
        missing = [name for name in names if name not in known]
        if missing:
            raise ValueError(f"'{missing[0]}' is not a column of this result: {', '.join(columns)}.")
        spec[key] = names
    if kind != "table" and kind not in {"heatmap"} and not (spec.get("x") and spec.get("y")):
        raise ValueError(f"A {kind} chart needs x (the category or date column) and y (the measures).")
    if value.get("unit") in {"%", ""}:
        spec["unit"] = value["unit"]
    for flag in ("omit_zero", "log"):
        if isinstance(value.get(flag), bool):
            spec[flag] = value[flag]
    reference = value.get("reference")
    if isinstance(reference, Mapping) and isinstance(reference.get("value"), (int, float)):
        spec["reference"] = {"value": reference["value"], "label": str(reference.get("label") or "")}
    return spec


def embeds(markdown: str) -> list[dict[str, str]]:
    """The embed fences in a reply, in order."""

    found = []
    for match in EMBED_BLOCK.finditer(markdown or ""):
        fields: dict[str, str] = {}
        for line in match.group(1).splitlines():
            field = _FIELD.match(line.strip())
            if field:
                fields[field.group(1)] = field.group(2).strip()
        found.append(fields)
    return found


def rewrite_embeds(markdown: str, artifact_for: Callable[[str], str | None]) -> str:
    """Point each fence at the artifact its result became; drop the rest.

    ``artifact_for`` is asked once per fence, in order, so one result shown
    twice (as two charts) is placed twice. A fence it has no artifact for is
    removed: printed, it would be stray text where a chart should be.
    """

    def replace(match: re.Match[str]) -> str:
        fields: dict[str, str] = {}
        for line in match.group(1).splitlines():
            field = _FIELD.match(line.strip())
            if field:
                fields[field.group(1)] = field.group(2).strip()
        artifact_id = artifact_for(fields.get("result") or "")
        if not artifact_id:
            return ""
        caption = f"caption: {fields['caption']}\n" if fields.get("caption") else ""
        return f"```embed\nartifact: {artifact_id}\n{caption}```"

    rewritten = EMBED_BLOCK.sub(replace, markdown or "")
    return re.sub(r"\n{3,}", "\n\n", rewritten).strip()
