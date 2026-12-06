"""A risk in the matrix with no control: a gap in design, raised as one.

A row of the risk and control matrix is a requirement — this risk is to be
controlled — and its control is the entity's answer. Where the planning basis
shows none, the drafter writes "No control identified" (the matrix template
says the gap "is a finding, not a row"), and that row is to the matrix what a
gap assessment's "not found" is to a register.

Nothing read it. The row's tests — which look for the risk itself, since there
is no control to test — rolled up into a control conclusion, so a row whose
tests found nothing would have read as an *effective* control that does not
exist, and the gap never reached the findings. Across three engagements, 30
of 84 drafted rows said it.

The marker is the control's own text, read here and nowhere else. A field
beside it would have changed every stored row's material hash, and the text
already says it: the drafter writes it in one form, an imported workbook in
any of the few forms a matrix uses for none, and an auditor marks a row by
writing it. A blank control is not a gap: blank is unknown, not absent.

What this module owns: whether a row has no control (:func:`no_control`),
the reference a finding stands on for the gap (``control_gap:<row id>``), and
the material that reference is hashed over.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping

#: The execution reference a finding cites for a risk with no control, and the
#: evidence kind its anchor carries. The row itself is the procedure's result,
#: as a register's answer is.
KIND = "control_gap"
#: The observation classification, apart from a register's ``design_gap`` so
#: that neither sweep resolves the other's observations.
CLASSIFICATION = "control_gap"
#: The row's conclusion: what the RCM calls a risk with no control.
CONCLUSION = "no_control"
#: The canonical text, as the drafter writes it.
NO_CONTROL_TEXT = "No control identified"

#: Control text that states there is none, after case and punctuation are
#: dropped. Exact matches only: "No control identified, but the manager
#: reviews…" describes a compensating control and is not a gap.
_NONE_STATED = frozenset({
    "no control identified",
    "no controls identified",
    "no control",
    "no controls",
    "no control in place",
    "no control exists",
    "none identified",
    "none",
    "nil",
})


def _normalized(value: object) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", str(value or "")).casefold().split())


def no_control(row: Mapping | None) -> bool:
    """Whether the row says the risk has no control."""

    if not isinstance(row, Mapping):
        return False
    text = row.get("control") if row.get("control") is not None else row.get("control_description")
    return _normalized(text) in _NONE_STATED


def ref(row_id: str) -> str:
    return f"{KIND}:{row_id}"


def row_id_of(reference: object) -> str:
    kind, separator, row_id = str(reference or "").partition(":")
    return row_id if separator and kind == KIND else ""


def control_objective(row: Mapping) -> str:
    """What a control over the risk would have to achieve, in the row's words.

    The drafter states each attribute of the control it expects as a
    requirement ("An underlying expense is not reimbursed more than once…").
    A row without them falls back to its stated criteria. A row made by hand
    gets one attribute whose requirement is the control's own text — here,
    that there is none — which states no objective and is skipped.
    """

    requirements = [
        str(item.get("requirement") or "").strip()
        for item in row.get("control_attributes") or ()
        if isinstance(item, Mapping)
        and str(item.get("requirement") or "").strip()
        and _normalized(item.get("requirement")) not in _NONE_STATED
    ]
    if requirements:
        return " ".join(dict.fromkeys(requirements))
    return str(row.get("criteria") or "").strip()


def material(row: Mapping) -> dict:
    """What the gap states, and all its hash covers: the risk, what a control
    would have to do, and that none was identified. Its tests, sign-off and
    roll-up are not the gap."""

    return {
        "row_id": str(row.get("id") or ""),
        "process": str(row.get("process") or ""),
        "risk": str(row.get("risk") or ""),
        "risk_rating": str(row.get("risk_rating") or ""),
        "control": str(row.get("control") or ""),
        "control_objective": control_objective(row),
    }


def gap_rows(rows: Iterable[Mapping]) -> list[Mapping]:
    return [row for row in rows if row.get("id") and no_control(row)]
