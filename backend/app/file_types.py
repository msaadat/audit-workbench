"""The file graph, declared: what each kind provides, needs, and is made by.

Framework chunk 4b (docs/agentic-audit-framework.md, "Files define the graph").
``artifact_kinds`` says what a kind *is*; this says where it sits in the
engagement's graph of files:

- **provides** — the roles it can stand in for. A role is an interface several
  kinds may implement: ``criteria`` (an item with an id, a criterion, the
  procedures that test it and a result — section 2's object model) and
  ``procedure`` (a test that produces a result).
- **needs** — its *content* needs: what a file of the kind cannot be valid
  without, however it was made. Each names a kind or a role, says whether it
  is required, and whether one or several are needed. What a *generator*
  reads is a production input and stays on the capability (its ``depends_on``,
  its context preset and its ``invalidate_on``), because an RCM imported from
  a workbook has no memorandum behind it and is no less an RCM for that.
- **produced_by / revised_by** — the capabilities, in any workflow, that write
  it or revise it in place.
- **imported / authored** — whether a person can bring one in or write one by
  hand. A need is met by a current file of the right kind however it was made.

Staleness is not declared here: it comes from what an artifact recorded
(``artifact_provenance``, ``artifact_currency``), and the one parent that never
holds anything stale is ``artifact_kinds.LIVE_REFS``.

Read since 4e: ``agent.file_graph`` turns a named file into the capabilities
that write it (``writers``) and keeps the producers of criteria kinds an
engagement declared it does not use out of a run (``providers``), and
``engagement.phase_of_capability`` places a capability by the kinds it
produces. Scheduling still follows ``depends_on``, not these needs:
``tests/test_file_types.py`` holds the declarations to the registries and to
``audit_workflow_v3``, and :data:`GRAPH_MISFITS` records, edge by edge, where
today's capability graph does not follow from the file graph.

Kinds whose file mode is ``internal`` (schemas, templates, knowledge packs)
are machinery, not files, and are not declared.
"""

from __future__ import annotations

from dataclasses import dataclass

#: The roles a kind can provide, and what each means.
ROLES: dict[str, str] = {
    "criteria": (
        "what should be true, item by item: an id, a criterion, the procedures "
        "that test it and a result (section 2's object model)"
    ),
    "procedure": "how a criterion is checked: a test that produces a result",
}


@dataclass(frozen=True)
class Need:
    """One content need: a kind or a role, required or not, one or several."""

    kind: str | None = None
    role: str | None = None
    required: bool = True
    many: bool = False
    note: str = ""

    def __post_init__(self) -> None:
        if (self.kind is None) == (self.role is None):
            raise ValueError("A need names exactly one of a kind or a role.")

    @property
    def target(self) -> str:
        return f"role:{self.role}" if self.role else str(self.kind)


@dataclass(frozen=True)
class FileType:
    kind: str
    provides: tuple[str, ...] = ()
    needs: tuple[Need, ...] = ()
    produced_by: tuple[str, ...] = ()
    revised_by: tuple[str, ...] = ()
    imported: bool = False
    authored: bool = False
    note: str = ""


FILE_TYPES: tuple[FileType, ...] = (
    # ---------------------------------------------------------------- inputs
    FileType(
        "document",
        revised_by=(
            "documents.text_ready",
            "documents.pages_transcribed",
            "documents.outline_ready",
            "documents.categorized",
            "documents.segmented",
            "documents.types_classified",
            "documents.evidence_read",
            "documents.schemas_stamped",
            "documents.analysis_chunks_ready",
            "documents.analysis_groups_merged",
        ),
        imported=True,
        note=(
            "Imported; the document pipeline adds to its file — text, pages, "
            "outline, category, type, readings and analysis chunks."
        ),
    ),
    FileType(
        "document_analysis",
        needs=(Need("document"),),
        produced_by=("documents.analysis_generated",),
        note="A member of its document's file.",
    ),
    FileType("table", imported=True),
    FileType(
        "join",
        needs=(Need("table", many=True, note="its two sides"),),
        produced_by=("data.joins_ready",),
        authored=True,
    ),
    # -------------------------------------------------------------- planning
    FileType(
        "planning",
        needs=(
            Need(
                "analysis_summary", required=False, many=True,
                note="The EDA memos inform the memorandum; none is a dependency of it.",
            ),
        ),
        produced_by=("planning.context_ready", "planning.apm_ready", "planning.cycle_ready"),
        revised_by=("planning.apm_revised",),
        imported=True,
        authored=True,
        note=(
            "The planning context, the memorandum (planning:apm) and the cycle "
            "(planning:cycle), which the RCM's file holds."
        ),
    ),
    FileType(
        "rcm",
        provides=("criteria",),
        produced_by=("planning.rcm_ready",),
        revised_by=("planning.rcm_revised",),
        imported=True,
        authored=True,
        note=(
            "No content need: an RCM imported from a workbook is an RCM. That it "
            "is drafted from the memorandum and the cycle is its generator's input."
        ),
    ),
    FileType(
        "cycle_ruleset",
        needs=(Need("planning", note="the cycle whose document roles it links"),),
        produced_by=("planning.cycle_ready",),
        revised_by=("tests.cycle_ruleset_approved",),
        authored=True,
        note="A member of the RCM's file; proposed with the cycle, then approved.",
    ),
    FileType(
        "procedure",
        note="The legacy work program: read-only, nothing writes it any more.",
    ),
    # ------------------------------------------------------------- fieldwork
    FileType(
        "datatest",
        provides=("procedure",),
        needs=(
            Need(
                role="criteria", required=False,
                note="An exploratory data test stands on its own today.",
            ),
            Need("table", many=True),
        ),
        produced_by=("tests.specified", "tests.promoted_from_analysis"),
        revised_by=("fieldwork.executed",),
        authored=True,
    ),
    FileType(
        "doctest",
        provides=("procedure",),
        needs=(
            Need(
                role="criteria", required=False,
                note="A standalone document test stands on its own today.",
            ),
            Need("document", required=False, many=True),
        ),
        produced_by=("tests.specified", "doc_tests.definitions_ready"),
        revised_by=("fieldwork.executed", "doc_tests.executed"),
        authored=True,
    ),
    FileType(
        "doctest_item",
        needs=(Need("doctest"),),
        produced_by=("tests.specified", "doc_tests.definitions_ready"),
        revised_by=("fieldwork.executed", "doc_tests.executed"),
        authored=True,
        note="A member of its document test's file.",
    ),
    FileType(
        "evidence_request",
        needs=(Need(role="criteria"), Need("doctest", required=False)),
        produced_by=("tests.specified",),
        note="Filed where a test's evidence is missing; the auditor answers it.",
    ),
    FileType(
        "observation",
        needs=(Need(role="procedure", note="the executed test it records the outcome of"),),
        produced_by=("results.rolled_up",),
    ),
    # ------------------------------------------------------------- reporting
    FileType(
        "consolidation",
        needs=(Need("observation", many=True, note="the exceptions it proposes are one"),),
        produced_by=("findings.consolidated",),
        note="A member of the findings register.",
    ),
    FileType(
        "finding",
        needs=(
            Need(role="criteria", note="at least one criteria item, with a result"),
            Need("observation", required=False, many=True),
        ),
        produced_by=("findings.drafted",),
        authored=True,
    ),
    FileType(
        "working_paper",
        needs=(
            Need(role="criteria", note="the row it documents"),
            Need(role="procedure", required=False, many=True),
        ),
        produced_by=("working_papers.generated",),
    ),
    FileType(
        "report",
        needs=(
            Need("finding", many=True),
            Need(role="criteria", many=True, note="the criteria files it reports on"),
        ),
        produced_by=("report.working_draft",),
        authored=True,
    ),
    # -------------------------------------------------------------- analysis
    FileType(
        "analysis",
        needs=(Need("table", many=True),),
        produced_by=("analysis.profiled", "analysis.register_ready", "analysis.definitions_ready"),
        revised_by=("analysis.executed",),
        authored=True,
    ),
    FileType(
        "analysis_summary",
        needs=(Need("analysis", many=True),),
        produced_by=("analysis.summarized",),
    ),
    FileType(
        "ruleset",
        needs=(Need("table"),),
        authored=True,
        note="A table's validation rules, written by the auditor.",
    ),
    FileType(
        "requirement_register",
        provides=("criteria",),
        produced_by=("documents.requirements_registered",),
        revised_by=("documents.requirements_mapped", "documents.checklist_scoped"),
        imported=True,
        authored=True,
        note=(
            "Requirements and the columns answering them: answered per "
            "instance it is a checklist, whose review scope column (filled by "
            "documents.checklist_scoped) says which requirements a reviewer "
            "asks of one instance; a gap assessment fills a coverage column "
            "against the policies named. Made from a document's extracted "
            "requirements, imported from a workbook, or written by hand."
        ),
    ),
    # ------------------------------------------------------- skills, free files
    FileType("skill", authored=True),
    FileType(
        "file",
        produced_by=("skills.ran",),
        note=(
            "Free files: work products of no built-in kind. A skill writes its "
            "output here; the agent (create_file, revise_file) and a person "
            "write Markdown working files. A draft until a person signs it off."
        ),
    ),
)

FILE_TYPE_BY_KIND: dict[str, FileType] = {item.kind: item for item in FILE_TYPES}


def file_type(kind: str) -> FileType:
    return FILE_TYPE_BY_KIND[str(kind)]


def providers(role: str) -> tuple[str, ...]:
    """The kinds that provide a role."""
    return tuple(item.kind for item in FILE_TYPES if role in item.provides)


def satisfiers(need: Need) -> tuple[str, ...]:
    """The kinds a need can be met by: the kind itself, or a role's providers."""
    return providers(need.role) if need.role else (str(need.kind),)


def writers(kind: str) -> tuple[str, ...]:
    """Every capability that writes or revises a kind."""
    item = FILE_TYPE_BY_KIND[str(kind)]
    return item.produced_by + item.revised_by


def kinds_written_by(capability_id: str) -> tuple[str, ...]:
    return tuple(item.kind for item in FILE_TYPES if capability_id in writers(item.kind))


#: The kinds a context source of each type reads, so a capability's preset
#: says which files its generator takes in. ``artifacts`` names no kind: its
#: sources are as various as the artifacts (a row, a draft, a run's register)
#: and are not classified here; the rest are machinery or the request itself.
SOURCE_TYPE_KINDS: dict[str, tuple[str, ...]] = {
    "documents": ("document", "document_analysis"),
    "tables": ("table", "join"),
    "analyses": ("analysis", "analysis_summary"),
    "planning": ("planning",),
    "artifacts": (),
    "instructions": (),
    "methodology": (),
    "templates": (),
    "staged_files": (),
    "audit_plan": (),
}

#: Edges of ``audit_workflow_v3`` between two file-writing capabilities that
#: neither a content need nor a declared production input explains — where
#: today's graph does not fit the file model. ``(dependency, dependent)``:
#: the dependent waits for the dependency. Each is a finding for 4e, which
#: will derive these edges from the file graph; the test holds this list to
#: exactly what the declarations leave unexplained, both ways.
GRAPH_MISFITS: dict[tuple[str, str], str] = {
    ("analysis.register_ready", "analysis.definitions_ready"): (
        "The definitions answer the assertion register's authored items, and "
        "the register is run-durable, not a file: a step beneath the analysis "
        "file rather than an edge between files."
    ),
    ("tests.cycle_ruleset_approved", "tests.specified"): (
        "A cycle test is written only from an approved ruleset, which "
        "tests.specified reads in its own code (cycle_rulesets.effective), "
        "through neither its context nor invalidate_on — so a ruleset approved "
        "after the tests were written stales nothing. The edge is a gate, and "
        "partial."
    ),
    ("tests.specified", "tests.promoted_from_analysis"): (
        "Ordering only: a promoted test is placed after the matrix's own tests "
        "exist. Promotion reads the analysis and the matrix, not those tests."
    ),
}

#: Capabilities whose ``Capability.produces`` disagrees with the kinds this
#: module says they write: ``capability -> (kinds produces lists that it does
#: not write, kinds it writes that produces does not list)``. ``produces``
#: feeds the operations index, so correcting it is a change of behaviour
#: and is left to its own step; the test holds this record exact.
PRODUCES_MISMATCHES: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    # Accepting a kind is not writing it: these read or report on tables.
    "sources.imported": (("table",), ()),
    "data.relationships_inferred": (("table",), ()),
    "data.join_utility_ready": (("table",), ()),
    "data.joins_ready": (("table",), ("join",)),
    # Prepares an analysis's input frames; writes no analysis.
    "analysis.inputs_ready": (("analysis",), ()),
    # The auditor's acts, which no unit performs.
    "documents.analysis_reviewed": (("document",), ()),
    "doc_tests.dispositioned": (("doctest",), ()),
    # Writing a member, or a kind beside the one named.
    "documents.analysis_generated": (("document",), ("document_analysis",)),
    "analysis.summarized": (("analysis",), ("analysis_summary",)),
    "planning.cycle_ready": ((), ("cycle_ruleset",)),
    "tests.cycle_ruleset_approved": (("ruleset",), ("cycle_ruleset",)),
    "tests.specified": ((), ("doctest_item", "evidence_request")),
    "fieldwork.executed": ((), ("doctest",)),
    "doc_tests.definitions_ready": ((), ("doctest_item",)),
    "working_papers.generated": (("procedure",), ("working_paper",)),
    # Annual audit plan revisions live in audit_plan workspaces; audit_plan is an
    # internal artifact kind rather than an engagement file type.
    "risk.revised": (("audit_plan",), ()),
}


__all__ = [
    "FILE_TYPES",
    "FILE_TYPE_BY_KIND",
    "GRAPH_MISFITS",
    "PRODUCES_MISMATCHES",
    "ROLES",
    "SOURCE_TYPE_KINDS",
    "FileType",
    "Need",
    "file_type",
    "kinds_written_by",
    "providers",
    "satisfiers",
    "writers",
]
