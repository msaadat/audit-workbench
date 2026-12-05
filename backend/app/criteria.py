"""The ``criteria`` interface (framework chunk 4c): section 2's object model as code.

Every audit is made of criteria (what should be true), procedures (how each is
checked) and a result per criterion. The RCM is one way of producing them — a
checklist (4d) and a requirement mapping (4d) are others — so what reads them
downstream (findings, the report, consolidation) asks this module, not the
matrix.

An **item** is one criterion in a criteria file in scope:

- ``ref`` — the typed reference a finding or an observation cites,
  ``<kind>:<id>`` (``rcm:RCM-1``). The item knows its file (``file_id``), so
  links run through items, not files.
- ``criterion`` — what should be true; ``title`` and ``group`` place it.
- ``procedures`` — the procedures that test it, typed (``datatest:DT-1``).
- ``result`` — one state in a vocabulary every provider shares, beside the
  provider's own word for it (``label``) and the tally it stands on.

The RCM is the first provider. Its result is the row's roll-up, as the last
``rcm_execution.rollup`` left it on the row: a caller that needs it current
runs the roll-up first (the report does), and nothing here recomputes one.

Stored references, during the transition. A finding's ``rcm_refs`` and an
observation's ``rcm_id`` stay authoritative for RCM rows; ``criteria_refs`` on
a finding and ``criterion_ref`` on an observation are written beside them by
every write path, and :func:`finding_refs` / :func:`observation_ref` read either
— a record written before 4c carries only the bare ids. They are not filled in
on hydration: adding a field to every stored record would change its material
hash and stale every artifact stamped against it.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Protocol

from . import doc_tests, engagement_files
from .workspaces import Workspace

#: The result vocabulary every provider maps onto.
RESULT_STATES = ("met", "partly_met", "not_met", "not_applicable", "no_conclusion")
#: States that conclude a criterion (``no_conclusion`` does not).
CONCLUDED_STATES = frozenset(RESULT_STATES) - {"no_conclusion"}

#: Procedure kinds a criterion can link to.
PROCEDURE_KINDS = ("datatest", "doctest")

#: A bare id in a stored reference is an RCM row: before 4c nothing else was.
LEGACY_KIND = "rcm"


@dataclass(frozen=True)
class Procedure:
    ref: str
    kind: str
    id: str
    title: str = ""
    status: str = ""


@dataclass(frozen=True)
class Result:
    """A criterion's result: the shared state, the provider's word, the tally."""

    state: str = "no_conclusion"
    label: str = ""
    procedures: int = 0
    completed: int = 0
    exceptions: int = 0
    open_exceptions: int = 0
    #: A stated limit on how far the result may be relied on (the RCM's
    #: evidence ceiling), or empty.
    limitation: str = ""

    @property
    def concluded(self) -> bool:
        return self.state in CONCLUDED_STATES


@dataclass(frozen=True)
class Item:
    ref: str
    kind: str
    id: str
    file_id: str
    criterion: str
    title: str = ""
    group: str = ""
    semantic_id: str = ""
    rating: str = ""
    procedures: tuple[Procedure, ...] = ()
    result: Result = field(default_factory=Result)

    @property
    def procedure_refs(self) -> tuple[str, ...]:
        return tuple(procedure.ref for procedure in self.procedures)

    def as_dict(self) -> dict:
        return {
            "ref": self.ref,
            "kind": self.kind,
            "id": self.id,
            "file_id": self.file_id,
            "criterion": self.criterion,
            "title": self.title,
            "group": self.group,
            "semantic_id": self.semantic_id,
            "rating": self.rating,
            "procedures": [
                {"ref": p.ref, "kind": p.kind, "id": p.id, "title": p.title, "status": p.status}
                for p in self.procedures
            ],
            "result": {
                "state": self.result.state,
                "label": self.result.label,
                "procedures": self.result.procedures,
                "completed": self.result.completed,
                "exceptions": self.result.exceptions,
                "open_exceptions": self.result.open_exceptions,
                "limitation": self.result.limitation,
            },
        }


class Tests:
    """The engagement's procedures, read once per call and grouped by the
    criterion they serve. Built from ``rcm_execution``'s Document Test index
    when the caller already has one, else from the stored tests, which answer
    "which row does this test serve" without rebuilding any population."""

    def __init__(self, workspace: Workspace, document_tests: object | None = None) -> None:
        records: list[tuple[str, dict]] = [
            ("datatest", item) for item in workspace.data_tests
        ]
        stored = (
            getattr(document_tests, "tests", None)
            if document_tests is not None
            else doc_tests.stored_tests(workspace)
        )
        records.extend(("doctest", item) for item in stored or ())
        self.by_ref: dict[str, tuple[Procedure, str]] = {}
        self.by_owner: dict[str, list[Procedure]] = {}
        for kind, record in records:
            test_id = str(record.get("id") or "")
            if not test_id:
                continue
            procedure = Procedure(
                ref=f"{kind}:{test_id}",
                kind=kind,
                id=test_id,
                title=str(record.get("title") or ""),
                status=str(record.get("status") or ""),
            )
            owner = test_criterion(record)
            self.by_ref[procedure.ref] = (procedure, owner)
            if owner:
                self.by_owner.setdefault(owner, []).append(procedure)
        for procedures in self.by_owner.values():
            procedures.sort(key=lambda value: (value.kind, value.id))

    def owner(self, test_id: str) -> str | None:
        """The criterion a test serves, by its bare id or its typed ref."""

        value = str(test_id or "")
        if ":" in value:
            hit = self.by_ref.get(value)
        else:
            hit = next(
                (self.by_ref[f"{kind}:{value}"] for kind in PROCEDURE_KINDS
                 if f"{kind}:{value}" in self.by_ref),
                None,
            )
        return (hit[1] or None) if hit else None

    def known(self, test_id: str) -> bool:
        value = str(test_id or "")
        if ":" in value:
            return value in self.by_ref
        return any(f"{kind}:{value}" in self.by_ref for kind in PROCEDURE_KINDS)


def test_criterion(test: Mapping) -> str:
    """A test's criterion. Tests still name their RCM row by ``rcm_id``."""

    rcm_id = str(test.get("rcm_id") or "")
    return ref(LEGACY_KIND, rcm_id) if rcm_id else ""


class Provider(Protocol):
    kind: str

    def items(self, workspace: Workspace, tests: Tests) -> list[Item]: ...

    def ids(self, workspace: Workspace) -> list[str]: ...


# -- the RCM ----------------------------------------------------------------

#: ``control_conclusion`` -> the shared result state.
RCM_STATES = {
    "effective": "met",
    "partially_effective": "partly_met",
    "ineffective": "not_met",
    "not_applicable": "not_applicable",
    "no_conclusion": "no_conclusion",
}


class RcmProvider:
    """The matrix's rows as criteria: the row's stated criteria (else its
    control) is the criterion, its linked tests the procedures, and its
    roll-up the result."""

    kind = "rcm"

    def ids(self, workspace: Workspace) -> list[str]:
        return [str(row.get("id")) for row in workspace.rcm if row.get("id")]

    def items(self, workspace: Workspace, tests: Tests) -> list[Item]:
        return [self.item(row, tests) for row in workspace.rcm if row.get("id")]

    def item(self, row: Mapping, tests: Tests) -> Item:
        row_id = str(row["id"])
        item_ref = ref(self.kind, row_id)
        located = engagement_files.file_of(self.kind, row_id)
        return Item(
            ref=item_ref,
            kind=self.kind,
            id=row_id,
            file_id=located[0] if located else "",
            criterion=str(row.get("criteria") or row.get("control") or "").strip(),
            # What an auditor calls a row by: its risk ("link to a risk").
            title=str(row.get("risk") or row.get("control") or "").strip(),
            group=str(row.get("process") or "").strip(),
            semantic_id=str(row.get("semantic_id") or ""),
            rating=str(row.get("risk_rating") or ""),
            procedures=tuple(tests.by_owner.get(item_ref, ())),
            result=rcm_result(row.get("execution_rollup")),
        )


def rcm_result(rollup: object) -> Result:
    """A row's ``execution_rollup`` read as a criterion's result."""

    if not isinstance(rollup, Mapping):
        return Result(label="no_conclusion")
    label = str(rollup.get("control_conclusion") or "no_conclusion")
    return Result(
        state=RCM_STATES.get(label, "no_conclusion"),
        label=label,
        procedures=int(rollup.get("tests") or 0),
        completed=int(rollup.get("completed") or 0),
        exceptions=int(rollup.get("exceptions") or 0),
        open_exceptions=int(rollup.get("open_exceptions") or 0),
        limitation=str(rollup.get("evidence_ceiling") or ""),
    )


PROVIDERS: dict[str, Provider] = {RcmProvider.kind: RcmProvider()}
KINDS = tuple(PROVIDERS)


# -- references ---------------------------------------------------------------


def ref(kind: str, item_id: str) -> str:
    return f"{kind}:{item_id}"


def parse(value: object) -> tuple[str, str]:
    """``(kind, id)`` of a criterion reference; a bare id is an RCM row."""

    text = str(value or "").strip()
    kind, separator, item_id = text.partition(":")
    if separator and kind in PROVIDERS:
        return kind, item_id
    return LEGACY_KIND, text


def normalize(value: object) -> str:
    return ref(*parse(value))


def normalize_many(values: Iterable[object] | None) -> list[str]:
    return list(dict.fromkeys(normalize(value) for value in values or () if str(value or "").strip()))


#: How a reference is named in a message to the auditor.
KIND_LABELS = {"rcm": "RCM row"}


def label(value: object) -> str:
    kind, item_id = parse(value)
    return f"{KIND_LABELS.get(kind, kind)} '{item_id}'"


def ids_of_kind(refs: Iterable[object] | None, kind: str) -> list[str]:
    return [item_id for item_kind, item_id in map(parse, refs or ()) if item_kind == kind and item_id]


def finding_refs(finding: Mapping) -> list[str]:
    """The criteria a finding cites.

    Each kind is read from one field. RCM rows come from the bare
    ``rcm_refs`` wherever the record has that field — every stored finding
    does, and the frontend still writes only it — so a row removed there is
    not kept alive by a stale ``criteria_refs``. Every other kind, and the RCM
    for a payload that carries only typed refs, comes from ``criteria_refs``.
    """

    typed = normalize_many(finding.get("criteria_refs"))
    if "rcm_refs" not in finding:
        return typed
    rows = [ref(LEGACY_KIND, str(value)) for value in finding.get("rcm_refs") or () if str(value or "").strip()]
    return normalize_many([*rows, *(value for value in typed if parse(value)[0] != LEGACY_KIND)])


def sync_finding_refs(finding: dict, criteria_refs: Iterable[object] | None = None) -> dict:
    """Write both stored forms from one list, keeping them in step.

    ``criteria_refs`` given: it is the whole list and ``rcm_refs`` is its RCM
    part. Not given: the bare ``rcm_refs`` win for the RCM, and any other
    kind's refs already held are kept.
    """

    refs = finding_refs(finding) if criteria_refs is None else normalize_many(criteria_refs)
    finding["criteria_refs"] = refs
    finding["rcm_refs"] = ids_of_kind(refs, LEGACY_KIND)
    return finding


def project_finding(finding: Mapping) -> dict:
    """A finding as the API serves it: ``criteria_refs`` always present, so a
    client reads one field whatever the record was written with."""

    return {**finding, "criteria_refs": finding_refs(finding)}


def project_observation(observation: Mapping) -> dict:
    return {**observation, "criterion_ref": observation_ref(observation)}


def observation_ref(observation: Mapping) -> str:
    """The criterion an observation was raised under, or ``""``."""

    value = str(observation.get("criterion_ref") or "")
    if value:
        return normalize(value)
    rcm_id = str(observation.get("rcm_id") or "")
    return ref(LEGACY_KIND, rcm_id) if rcm_id else ""


# -- reading ------------------------------------------------------------------


def known_refs(workspace: Workspace, *, kinds: Iterable[str] | None = None) -> set[str]:
    """Every criterion reference in scope, without reading a procedure."""

    return {
        ref(kind, item_id)
        for kind in (kinds or KINDS)
        for item_id in PROVIDERS[kind].ids(workspace)
    }


def items(
    workspace: Workspace,
    *,
    kinds: Iterable[str] | None = None,
    procedures: bool = True,
    tests: Tests | None = None,
    document_tests: object | None = None,
) -> list[Item]:
    """The criteria items of every file in scope, in each file's own order.

    ``procedures=False`` reads no test at all and leaves every item's
    ``procedures`` empty — for a caller that only places or names items.
    """

    if not procedures:
        tests = _NO_TESTS
    tests = tests or Tests(workspace, document_tests)
    return [
        item for kind in (kinds or KINDS) for item in PROVIDERS[kind].items(workspace, tests)
    ]


def by_ref(workspace: Workspace, **kwargs) -> dict[str, Item]:
    return {item.ref: item for item in items(workspace, **kwargs)}


def resolve(workspace: Workspace, value: object, **kwargs) -> Item | None:
    """One item by reference (a bare id is an RCM row), or ``None``."""

    target = normalize(value)
    kind, _ = parse(target)
    return by_ref(workspace, kinds=(kind,), **kwargs).get(target)


def groups(workspace: Workspace, refs: Iterable[object], *, semantic: Iterable[object] = ()) -> list[str]:
    """The group names (an RCM row's process) the given criteria sit under.

    A regenerated matrix keeps a row's semantic id while changing its id, so
    ``semantic`` ids still name the group once a referenced row is gone.
    """

    wanted = set(normalize_many(refs))
    semantic_ids = {str(value) for value in semantic or () if str(value or "").strip()}
    return sorted({
        item.group
        for item in items(workspace, procedures=False)
        if item.group
        and (item.ref in wanted or (item.semantic_id and item.semantic_id in semantic_ids))
    })


class _NoTests(Tests):
    """For reads that never look at procedures."""

    def __init__(self) -> None:  # noqa: D107 - no tests to read
        self.by_ref = {}
        self.by_owner = {}


_NO_TESTS = _NoTests()
