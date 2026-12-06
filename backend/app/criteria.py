"""The ``criteria`` interface (framework chunk 4c): section 2's object model as code.

Every audit is made of criteria (what should be true), procedures (how each is
checked) and a result per criterion. The RCM is one way of producing them — a
requirement register (4d), filled by hand as a checklist or by a gap
assessment, is another — so what reads them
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

from . import control_gaps, doc_tests, engagement_files, rcm_files, requirement_registers
from .workspaces import Workspace, WorkspaceError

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
        #: The test records themselves, by procedure ref. The roll-up marks its
        #: derived status onto these, so with a Document Test index they are
        #: the index's own copies.
        self.records: dict[str, dict] = {}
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
            self.records[procedure.ref] = record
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
    """A test's criterion, or ``""`` when it is exploratory.

    The same rule as a finding's: ``rcm_id`` is authoritative for an RCM row,
    and ``criterion_ref`` holds any other kind. A test linked to a row stores
    no ``criterion_ref`` at all, so no stored test changed shape.
    """

    rcm_id = str(test.get("rcm_id") or "")
    if rcm_id:
        return ref(LEGACY_KIND, rcm_id)
    typed = str(test.get("criterion_ref") or "")
    if typed and parse(typed)[0] != LEGACY_KIND:
        return normalize(typed)
    return ""


def test_link(workspace: Workspace, value: object) -> tuple[str | None, str | None]:
    """Resolve the criterion a test is linked to: ``(rcm_id, criterion_ref)``
    to store, exactly one of them set — or neither, for an exploratory test."""

    text = str(value or "").strip()
    if not text:
        return None, None
    target = normalize(text)
    if target not in known_refs(workspace, kinds=(parse(target)[0],)):
        raise WorkspaceError(f"{label(target)} not found.")
    kind, item_id = parse(target)
    return (item_id, None) if kind == LEGACY_KIND else (None, target)


class Provider(Protocol):
    """A source of criteria. Reading: ``ids`` and ``items``. Rolling up — the
    roll-up computes each item's tally over its procedures and the shared
    state (:func:`combine`); the provider says what that state is called in
    its own vocabulary, may qualify it (the RCM's evidence ceiling), and
    stores the result where its record keeps it."""

    kind: str

    def items(self, workspace: Workspace, tests: Tests) -> list[Item]: ...

    def ids(self, workspace: Workspace) -> list[str]: ...

    def record(self, workspace: Workspace, item_id: str) -> dict | None: ...

    def conclude(self, record: Mapping, state: str, procedure_rollups: list[dict]) -> dict: ...

    def store(self, workspace: Workspace, record: dict, rollup: dict) -> None: ...


# -- the result, from procedures ---------------------------------------------


def procedure_state(procedure_rollup: Mapping) -> str:
    """One procedure's conclusion as a shared state. A test concludes in the
    control vocabulary (``effective`` ...), whatever it is linked to."""

    label = str(procedure_rollup.get("control_conclusion") or "no_conclusion")
    return RCM_STATES.get(label, "no_conclusion")


def combine(states: Iterable[str]) -> str:
    """A criterion's state from the states of the procedures that feed it.

    The worst wins: one procedure not met is the criterion not met, one partly
    met is partly met. Met only when every procedure is met, not applicable
    only when every one is; any other mix — or none — reaches no conclusion.
    """

    values = list(states)
    if "not_met" in values:
        return "not_met"
    if "partly_met" in values:
        return "partly_met"
    if values and all(value == "met" for value in values):
        return "met"
    if values and all(value == "not_applicable" for value in values):
        return "not_applicable"
    return "no_conclusion"


# -- the RCM ----------------------------------------------------------------

#: ``control_conclusion`` -> the shared result state.
RCM_STATES = {
    "effective": "met",
    "partially_effective": "partly_met",
    "ineffective": "not_met",
    "not_applicable": "not_applicable",
    "no_conclusion": "no_conclusion",
    # A risk with no control: not met, and not a control tested and found
    # wanting either. Its tests say whether the risk occurred.
    control_gaps.CONCLUSION: "not_met",
}
#: And back: what the RCM calls each state a control's tests reach.
RCM_LABELS = {
    state: label for label, state in RCM_STATES.items() if label != control_gaps.CONCLUSION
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
        return Item(
            ref=item_ref,
            kind=self.kind,
            id=row_id,
            # Its matrix (framework 4f): ``rcm.default`` unless it was put in another.
            file_id=rcm_files.file_id(rcm_files.instance_of(row)),
            # A row with no control has no control to be its criterion: what
            # one would have to achieve is, or the risk it would answer.
            criterion=(
                str(row.get("criteria") or "").strip()
                or (
                    control_gaps.control_objective(row) or str(row.get("risk") or "")
                    if control_gaps.no_control(row)
                    else str(row.get("control") or "")
                ).strip()
            ),
            # What an auditor calls a row by: its risk ("link to a risk").
            title=str(row.get("risk") or row.get("control") or "").strip(),
            group=str(row.get("process") or "").strip(),
            semantic_id=str(row.get("semantic_id") or ""),
            rating=str(row.get("risk_rating") or ""),
            procedures=tuple(tests.by_owner.get(item_ref, ())),
            result=rcm_result(row.get("execution_rollup")),
        )

    def record(self, workspace: Workspace, item_id: str) -> dict | None:
        return next((row for row in workspace.rcm if str(row.get("id")) == str(item_id)), None)

    def conclude(self, record: Mapping, state: str, procedure_rollups: list[dict]) -> dict:
        """The row's control conclusion, held to its evidence ceiling.

        The ceiling stops an *agent-derived* conclusion outrunning the evidence
        class behind it. Where the auditor set that conclusion by hand, it is
        their judgment and it stands: the ceiling is still recorded as a stated
        limitation on the row, but it no longer rewrites the answer.
        Downgrading a conclusion an auditor signed would leave the file
        asserting something nobody decided.
        """

        from . import rcm_execution

        if control_gaps.no_control(record):
            # Whatever its tests found, there is no control for them to have
            # shown effective: they say whether the risk occurred, and the
            # finding on the gap reports that.
            return {
                "control_conclusion": control_gaps.CONCLUSION,
                "evidence_ceiling": "",
                "evidence_ceiling_applied": False,
            }
        label = RCM_LABELS[state]
        ceiling = ""
        applied = False
        if label == "effective":
            ceiling = rcm_execution._evidence_ceiling(record, procedure_rollups)
            contributing = [
                item for item in procedure_rollups
                if rcm_execution.counts_toward_row_conclusion(item)
            ]
            auditor_concluded = bool(contributing) and all(
                item.get("control_conclusion_source") == "auditor" for item in contributing
            )
            if ceiling and not auditor_concluded:
                label = "partially_effective"
                applied = True
        return {
            "control_conclusion": label,
            "evidence_ceiling": ceiling,
            # Whether that ceiling changed the answer, or is recorded beside a
            # conclusion the auditor owns.
            "evidence_ceiling_applied": applied,
        }

    def store(self, workspace: Workspace, record: dict, rollup: dict) -> None:
        record["execution_rollup"] = rollup
        record["updated"] = workspace._updated_now()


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


# -- requirement registers ------------------------------------------------------


class RegisterProvider:
    """Each requirement of every register as a criterion (chunk 4d).

    The requirement is the criterion, the tests linked to it by
    ``criterion_ref`` its procedures. Its result is the auditor's answer where
    one is given — the worst of its answered result columns, read live — and
    otherwise what its tests concluded at the last roll-up. An answer is a
    judgment someone made about the requirement; the tests stand in only for
    the judgment nobody has written down yet.
    """

    kind = requirement_registers.CRITERIA_KIND

    def ids(self, workspace: Workspace) -> list[str]:
        return [
            f"{register['id']}/{item['id']}"
            for register in requirement_registers.registers(workspace)
            for item in requirement_registers.items(register)
            if item.get("id")
        ]

    def items(self, workspace: Workspace, tests: Tests) -> list[Item]:
        return [
            self.item(register, item, tests)
            for register in requirement_registers.registers(workspace)
            for item in requirement_registers.items(register)
            if item.get("id")
        ]

    def item(self, register: Mapping, item: Mapping, tests: Tests) -> Item:
        item_id = f"{register['id']}/{item['id']}"
        item_ref = ref(self.kind, item_id)
        requirement = str(item.get("requirement") or "").strip()
        return Item(
            ref=item_ref,
            kind=self.kind,
            id=item_id,
            file_id=f"{requirement_registers.KIND}.{register['id']}",
            criterion=requirement,
            title=f"{item['id']} — {requirement}" if requirement else str(item["id"]),
            group=str(item.get("section") or register.get("title") or "").strip(),
            procedures=tuple(tests.by_owner.get(item_ref, ())),
            result=register_result(item),
        )

    def record(self, workspace: Workspace, item_id: str) -> dict | None:
        register_id, requirement_id = requirement_registers.split_id(item_id)
        register = requirement_registers.find(workspace, register_id)
        return requirement_registers.find_item(register, requirement_id) if register else None

    def conclude(self, record: Mapping, state: str, procedure_rollups: list[dict]) -> dict:
        answered = requirement_registers.answer_state(record)
        return {
            "tests_state": state,
            "state": answered or state,
            "source": "answers" if answered else "tests",
        }

    def store(self, workspace: Workspace, record: dict, rollup: dict) -> None:
        # A requirement nobody tests carries no roll-up: writing an empty one
        # into every row of an imported register would change the file for
        # nothing.
        if rollup.get("tests") or "execution_rollup" in record:
            record["execution_rollup"] = rollup


def register_result(item: Mapping) -> Result:
    """A requirement's result: its answer, else its tests' last roll-up."""

    rollup = item.get("execution_rollup") if isinstance(item.get("execution_rollup"), Mapping) else {}
    tally = {
        "procedures": int(rollup.get("tests") or 0),
        "completed": int(rollup.get("completed") or 0),
        "exceptions": int(rollup.get("exceptions") or 0),
        "open_exceptions": int(rollup.get("open_exceptions") or 0),
    }
    answered = requirement_registers.answer_state(item)
    if answered is not None:
        return Result(state=answered, label=requirement_registers.answer_label(item), **tally)
    state = str(rollup.get("tests_state") or "no_conclusion")
    if state not in RESULT_STATES:
        state = "no_conclusion"
    return Result(state=state, label=state, **tally)


PROVIDERS: dict[str, Provider] = {
    RcmProvider.kind: RcmProvider(),
    RegisterProvider.kind: RegisterProvider(),
}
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
KIND_LABELS = {"rcm": "RCM row", "requirement": "Requirement"}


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
    files: Iterable[str] | None = None,
    procedures: bool = True,
    tests: Tests | None = None,
    document_tests: object | None = None,
) -> list[Item]:
    """The criteria items of every file in scope, in each file's own order.

    ``files`` narrows to those criteria files (``sources`` gives the
    engagement's). ``procedures=False`` reads no test at all and leaves every
    item's ``procedures`` empty — for a caller that only places or names items.
    """

    if not procedures:
        tests = _NO_TESTS
    tests = tests or Tests(workspace, document_tests)
    wanted = None if files is None else set(files)
    return [
        item
        for kind in (kinds or KINDS)
        for item in PROVIDERS[kind].items(workspace, tests)
        if wanted is None or item.file_id in wanted
    ]


# -- the engagement's criteria sources (framework 4e) ---------------------------

#: The RCM's one file until 4f gives it instances.
RCM_FILE = f"{LEGACY_KIND}.{engagement_files.DEFAULT_INSTANCE}"


def present_sources(workspace: Workspace) -> list[str]:
    """The criteria files that hold at least one item, RCM first."""

    held = [matrix["file_id"] for matrix in rcm_files.instances(workspace) if matrix["rows"]]
    return held + [
        f"{requirement_registers.KIND}.{record['id']}"
        for record in requirement_registers.registers(workspace)
        if requirement_registers.items(record)
    ]


def _exists(workspace: Workspace, file_id: str) -> bool:
    kind, _, instance = file_id.partition(".")
    if kind == rcm_files.KIND:
        return rcm_files.exists(workspace, instance)
    return kind == requirement_registers.KIND and requirement_registers.find(workspace, instance) is not None


def declared_sources(workspace: Workspace) -> list[str]:
    """The engagement's own declaration, less any file since removed; empty
    when it made none."""

    return [value for value in workspace.criteria_sources if _exists(workspace, value)]


def sources(workspace: Workspace) -> list[str]:
    """The criteria files the findings register and the report draw on.

    The engagement's declaration where it made one, less any file since
    removed; otherwise every criteria file that holds items, and the RCM's
    when none does — so an engagement nobody declared anything for is planned
    as a controls audit, as it always was. That declaration is all that is
    left of a "methodology".
    """

    return declared_sources(workspace) or present_sources(workspace) or [RCM_FILE]


def sources_payload(workspace: Workspace) -> dict:
    """The declaration as the page reads it: what is used, whether by choice,
    and every criteria file that could be."""

    used = sources(workspace)
    files = [
        {"id": matrix["file_id"], "kind": rcm_files.KIND, "title": matrix["title"], "items": matrix["rows"]}
        for matrix in rcm_files.instances(workspace)
    ]
    files += [
        {
            "id": f"{requirement_registers.KIND}.{record['id']}",
            "kind": requirement_registers.KIND,
            "title": str(record.get("title") or record["id"]),
            "items": len(requirement_registers.items(record)),
        }
        for record in requirement_registers.registers(workspace)
    ]
    return {
        "sources": used,
        "declared": bool(declared_sources(workspace)),
        "files": [{**entry, "used": entry["id"] in used} for entry in files],
    }


def set_sources(workspace: Workspace, file_ids: Iterable[object]) -> dict:
    """Declare the engagement's criteria files; an empty list returns to the
    default (every criteria file that holds items)."""

    chosen = list(dict.fromkeys(str(value).strip() for value in file_ids or () if str(value).strip()))
    for value in chosen:
        if not _exists(workspace, value):
            raise WorkspaceError(f"'{value}' is not a criteria file of this engagement.")
    workspace.criteria_sources = chosen
    workspace.save()
    return sources_payload(workspace)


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
