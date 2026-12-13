"""The artifact kinds an engagement holds: one declaration per kind.

A kind is what the ref grammar's prefix names — ``rcm`` in ``rcm:RCM-A52EC3``,
``planning`` in ``planning:apm`` — and this module is the one place that says
what each one is: where it lives in the workspace folder, whether the auditor
sees it as one file or as one item among a bundle, which page shows it, and how
a model may see it. The artifact index lists by these kinds, the material
projection hashes by them, and an architecture test fails when the workspace
grows a folder no kind and no runtime declaration claims.

Declarations only. Nothing here reads a workspace, so the layers that may not
touch storage — the capability declarations, the context presets — can still
ask what a kind is.

Step 1a of the framework's file model (docs/agentic-audit-framework.md). The
``model_view`` rule is declared here and enforced where files first reach a
model generically (step 3); until then each context preset keeps enforcing its
own permissions, and nothing here widens them.
"""

from __future__ import annotations

from dataclasses import dataclass

#: How an artifact appears to the auditor.
#: ``single`` — one file (the memorandum, the report).
#: ``bundle`` — many records shown together as one item (the matrix, the
#: findings register); each record keeps its own identity and revision.
#: ``member`` — part of another kind's file, addressable on its own (a document
#: test's question item).
SHAPES = frozenset({"single", "bundle", "member"})

#: Where an artifact comes from.
#: ``input`` — brought into the engagement (an imported table or document).
#: ``work_product`` — what the engagement produces and a person signs off.
#: ``derived`` — recomputable from other artifacts (a suggestion set, a
#: generated analysis, a document's induced schema).
ORIGINS = frozenset({"input", "work_product", "derived"})

#: How a model may see an artifact of the kind.
#: ``record`` — the bounded structured record.
#: ``text`` — the prose, read whole within a bound.
#: ``document_context`` — only through the bounded document context
#: (pages, excerpts, extracted records), never the file.
#: ``schema_only`` — schema, profile and computed results; never rows. The
#: declared row-level doors in AGENTS.md are permissions of context presets,
#: not of the kind.
#: ``none`` — not shown to a model.
MODEL_VIEWS = frozenset({"record", "text", "document_context", "schema_only", "none"})


@dataclass(frozen=True)
class ArtifactKind:
    """One kind of artifact, as everything that lists, hashes or shows it reads it."""

    name: str
    #: What one artifact of the kind is called.
    label: str
    shape: str
    origin: str
    model_view: str
    #: Workspace-relative paths (folders or files) this kind owns. A folder
    #: claims everything beneath it unless another kind claims a deeper path.
    storage: tuple[str, ...] = ()
    #: What a bundle is called when it is shown as one item in the folder.
    bundle_label: str = ""
    #: The frontend destination that shows it (``useWorkspaceNavigation``).
    viewer: str | None = None
    #: For a ``member``: the kind whose file holds it.
    parent: str | None = None
    #: Kinds whose artifacts are a fixed set of named singletons rather than
    #: records with generated ids (``planning:apm``, ``report:working``).
    fixed_ids: tuple[str, ...] = ()
    #: Whether the artifact index lists it. A kind can be registered — its
    #: folder claimed, its refs resolvable — before it is worth listing.
    indexed: bool = True
    note: str = ""


KINDS: tuple[ArtifactKind, ...] = (
    ArtifactKind(
        "planning", "Planning artifact", "single", "work_product", "text",
        storage=(
            "Planning/context.json",
            "Planning/APM.md",
            "Planning/risk_extract.json",
            "Planning/.delta",
            "Planning/.revisions",
        ),
        viewer="apm",
        fixed_ids=("context", "apm", "cycle"),
        note=(
            "The planning context, the memorandum, the risk assessment extract "
            "(when started from an annual audit plan) and the cycle design. Change "
            "assessments (.delta) and revision records (.revisions) are filed "
            "beside them; the index lists the memorandum."
        ),
    ),
    ArtifactKind(
        "rcm", "RCM row", "bundle", "work_product", "record",
        storage=("Planning/RCM", "Planning/.retired_rcm.json", "Planning/.considered_rcm.json"),
        bundle_label="Risk and control matrix",
        viewer="rcm",
    ),
    ArtifactKind(
        "procedure", "Procedure", "bundle", "work_product", "record",
        storage=("Planning/Procedures",),
        bundle_label="Work program",
        note="Legacy work program, kept for compatibility; the active model is RCM-first.",
    ),
    ArtifactKind(
        "cycle_ruleset", "Cycle ruleset", "bundle", "work_product", "record",
        storage=("CycleRulesets",),
        bundle_label="Cycle rulesets",
        viewer="cycle",
    ),
    ArtifactKind(
        "datatest", "Data test", "bundle", "work_product", "record",
        storage=("DataTests", "DataTestResults"),
        bundle_label="Data tests",
        viewer="data-tests",
    ),
    ArtifactKind(
        "doctest", "Document test", "bundle", "work_product", "record",
        storage=("DocTests",),
        bundle_label="Document tests",
        viewer="doc-tests",
    ),
    ArtifactKind(
        "doctest_item", "Document test item", "member", "work_product", "record",
        viewer="doc-tests",
        parent="doctest",
    ),
    ArtifactKind(
        "observation", "Observation", "bundle", "work_product", "record",
        storage=("Observations",),
        bundle_label="Observations",
        viewer="rcm",
    ),
    ArtifactKind(
        "consolidation", "Suggested consolidation", "bundle", "derived", "record",
        storage=("Findings/.consolidation",),
        bundle_label="Suggested consolidations",
        viewer="findings",
        note="Only the suggestion set made against today's exceptions is listed.",
    ),
    ArtifactKind(
        "finding", "Finding", "bundle", "work_product", "record",
        storage=("Findings",),
        bundle_label="Findings register",
        viewer="findings",
    ),
    ArtifactKind(
        "report", "Report", "single", "work_product", "text",
        storage=("Reports",),
        viewer="report",
        fixed_ids=("working", "draft"),
    ),
    ArtifactKind(
        "working_paper", "Working paper", "bundle", "work_product", "text",
        storage=("WorkingPapers",),
        bundle_label="Working papers",
        viewer="rcm",
        note="One per RCM row, keyed by the row's id.",
    ),
    ArtifactKind(
        "analysis", "Saved analysis", "bundle", "work_product", "record",
        storage=("Analyses",),
        bundle_label="Saved analyses",
        viewer="analysis",
        note="Flagged rows live in Analyses/.results, beside the definitions.",
    ),
    ArtifactKind(
        "analysis_summary", "EDA memo", "bundle", "derived", "text",
        storage=("Files/Analysis", "Analyses/.summary.json"),
        bundle_label="EDA memos",
        viewer="analysis",
        note=(
            "One per scope of tables, each a native file: a row in the "
            "workspace database and its Markdown under Files/Analysis. "
            "``current`` is the engagement-wide memo; Analyses/.summary.json, "
            "the single memo it replaced, migrates on first read."
        ),
    ),
    ArtifactKind(
        "ruleset", "Validation ruleset", "bundle", "work_product", "record",
        storage=("Validation",),
        bundle_label="Validation rulesets",
        viewer="data",
    ),
    ArtifactKind(
        "document", "Document", "bundle", "input", "document_context",
        storage=("Documents",),
        bundle_label="Documents",
        viewer="documents",
        note=(
            "The source files and every per-document sidecar: inventory, "
            "extracted text, outline, search index, type and evidence reading."
        ),
    ),
    ArtifactKind(
        "document_analysis", "Document analysis", "member", "derived", "text",
        storage=("Documents/.analysis",),
        viewer="documents",
        parent="document",
        indexed=False,
        note="Reached through its document rather than listed beside it.",
    ),
    ArtifactKind(
        "requirement_register", "Requirement register", "bundle", "work_product", "record",
        storage=(
            "Files/Requirement registers", "Files/Requirement mappings", "Documents/.requirements",
        ),
        bundle_label="Requirement registers",
        viewer="registers",
        note=(
            "Requirements on the left, the columns that answer them on the "
            "right; a checklist and a gap assessment are both registers. One "
            "native file each: a row in the workspace database and its content "
            "under Files/Requirement registers. Each requirement is a criterion "
            "(requirement:<register id>/<item id>). The requirement mappings "
            "that came before (Files/Requirement mappings, and before that "
            "Documents/.requirements) migrate into registers on first read."
        ),
    ),
    ArtifactKind(
        "document_schema", "Document schema", "bundle", "derived", "record",
        storage=("DocumentSchemas", "DocumentMasters"),
        bundle_label="Document schemas",
        viewer="documents",
        note="Keyed by document type; the accumulating masters are filed beside them.",
    ),
    ArtifactKind(
        "evidence_request", "Evidence request", "bundle", "work_product", "record",
        storage=("EvidenceRequests",),
        bundle_label="Evidence requests",
    ),
    ArtifactKind(
        "table", "Table", "bundle", "input", "schema_only",
        storage=("Data",),
        bundle_label="Data",
        viewer="data",
        note="Registered in the manifest; joins are listed as tables too.",
    ),
    ArtifactKind(
        "join", "Join", "member", "derived", "schema_only",
        viewer="data",
        parent="table",
        indexed=False,
        note="Declared in the manifest and listed as a table.",
    ),
    ArtifactKind(
        "skill", "Skill", "bundle", "work_product", "text",
        storage=("Skills",),
        bundle_label="Skills",
        note=(
            "Auditor-authored capabilities: SKILL.md, an output schema, an "
            "optional script and example, with every saved version kept. "
            "Reusable skills live in the owner's home; a workspace skill "
            "shadows a reusable one of the same name."
        ),
    ),
    ArtifactKind(
        "file", "File", "bundle", "work_product", "record",
        storage=("Files",),
        bundle_label="Files",
        note=(
            "Free files: work products of no built-in kind, such as a skill's "
            "output. Each carries its own output kind (``generic`` unless the "
            "producer names one) and its provenance. Each is a row in the "
            "workspace database's ``files`` table and its content a real file, "
            "under ``Files/Working files/`` by default."
        ),
    ),
    ArtifactKind(
        "template", "Template", "bundle", "work_product", "text",
        storage=("Templates",),
        bundle_label="Templates",
        indexed=False,
        note="Workspace overrides of the editable templates.",
    ),
    ArtifactKind(
        "knowledge_pack", "Knowledge pack", "bundle", "work_product", "text",
        storage=("KnowledgePacks",),
        bundle_label="Knowledge packs",
        indexed=False,
        note="Workspace-scoped methodology packs; reusable packs live in the owner's home.",
    ),
    ArtifactKind(
        "audit_plan", "Audit plan", "bundle", "work_product", "record",
        storage=("Plan",),
        bundle_label="Audit plan",
        indexed=False,
        note="Annual risk assessment methodology, yearly assessments, plan lines and change logs.",
    ),
)

#: Workspace paths that hold no artifact: the engagement's machinery. Each is
#: here for its own reason, so a new folder cannot hide among them unnoticed.
RUNTIME_PATHS: dict[str, str] = {
    "workspace.sqlite": "the manifest: identity, revision, and table and join declarations",
    "workspace.json": "the manifest before chunk 4a′, migrated to workspace.sqlite on open",
    "workspace.legacy.json": "the pre-migration manifest, kept as a read-only backup",
    "AgentRuns": "durable run records and their proposal, context and receipt sidecars",
    "AssistantChats": "chat transcripts and their artifacts",
    "Imports": "staged intake batches before they are applied",
    ".Checkpoints": "content-addressed restore points",
    ".Transactions": "the linked-write journal",
    ".status": "the stored stage states",
    "telemetry.db": "debug traces, activity and run events",
    "Debug": "the retired telemetry folder",
    "AIActivity": "the retired activity log",
}

KIND_BY_NAME: dict[str, ArtifactKind] = {kind.name: kind for kind in KINDS}


# --------------------------------------------------------------------------- #
# How each kind joins the file model (framework step 4a)
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class FileMode:
    """How a kind's artifacts are presented as engagement files.

    ``native`` — files of this kind are stored as files (the ``Files``
    collection). ``projected`` — the kind keeps its own storage and an adapter
    presents it as files, nothing moved on disk. ``member`` — its records sit
    inside another kind's file (a cycle ruleset inside its RCM). ``internal`` —
    machinery an auditor would not recognise, review or sign off, so it is no
    file at all.

    ``grain`` says how a native or projected kind divides into files: one file
    for all its records (``bundle`` — the matrix, the findings register) or one
    file per record (``item`` — each document, each table, each skill).

    ``folder`` is where a file of the kind sits in the folder view (1g): one
    of :data:`FOLDERS`, declared for every native or projected kind.
    """

    mode: str
    grain: str = ""
    of: str | None = None
    note: str = ""
    folder: str = ""


FILE_MODE_VALUES = frozenset({"native", "projected", "member", "internal"})

#: The folder view's top level (framework 1g), in the order it is drawn: what
#: came in, then what was made of it, stage by stage, then the auditor's own
#: files and skills. A folder is a place a file is found, not a phase gate.
FOLDERS: tuple[tuple[str, str], ...] = (
    ("inputs", "Inputs"),
    ("planning", "Planning"),
    ("analysis", "Analysis"),
    ("fieldwork", "Fieldwork"),
    ("reporting", "Reporting"),
    ("files", "Files"),
    ("skills", "Skills"),
)
FILE_GRAINS = frozenset({"bundle", "item"})

FILE_MODES: dict[str, FileMode] = {
    # One file each: the memorandum (planning:apm) and the planning context.
    # The cycle is a member of the RCM file — see ``engagement_files``.
    "planning": FileMode("projected", "item", folder="planning"),
    # An RCM file is the cycle, its rulesets and its rows together; one per
    # matrix (``rcm.default``, and ``rcm.<MTX-id>`` for each in ``rcm_files``).
    "rcm": FileMode("projected", "bundle", folder="planning"),
    "cycle_ruleset": FileMode("member", of="rcm"),
    "procedure": FileMode("projected", "bundle", folder="fieldwork"),
    "datatest": FileMode("projected", "bundle", folder="fieldwork"),
    "doctest": FileMode("projected", "bundle", folder="fieldwork"),
    "doctest_item": FileMode("member", of="doctest"),
    "observation": FileMode("projected", "bundle", folder="fieldwork"),
    "finding": FileMode("projected", "bundle", folder="reporting"),
    "consolidation": FileMode("member", of="finding"),
    "report": FileMode("projected", "bundle", folder="reporting"),
    "working_paper": FileMode("projected", "bundle", folder="fieldwork"),
    "analysis": FileMode("projected", "bundle", folder="analysis"),
    "analysis_summary": FileMode(
        "projected", "item", folder="analysis",
        note=(
            "Stored natively (the files table, Files/Analysis), several per "
            "engagement; presented one file per memo as analysis_summary.<id>."
        ),
    ),
    "ruleset": FileMode("projected", "bundle", folder="analysis"),
    "document": FileMode("projected", "item", folder="inputs"),
    "document_analysis": FileMode("member", of="document"),
    "requirement_register": FileMode(
        "projected", "item", folder="planning",
        note="Stored natively (the files table, Files/Requirement registers), several per engagement.",
    ),
    "document_schema": FileMode(
        "internal", note="Induced vocabulary the pipeline reads; nobody signs a schema off."
    ),
    "evidence_request": FileMode("projected", "bundle", folder="fieldwork"),
    "table": FileMode("projected", "item", folder="inputs"),
    "join": FileMode("member", of="table", note="A join is listed and read as a table."),
    "skill": FileMode("projected", "item", folder="skills"),
    "file": FileMode("native", "item", folder="files"),
    "template": FileMode(
        "internal", note="Workspace configuration, not engagement work; joins with the folder view."
    ),
    "knowledge_pack": FileMode(
        "internal", note="Methodology the capabilities read, not engagement work."
    ),
    "audit_plan": FileMode(
        "internal", note="Annual audit plan data; lives only in audit_plan workspaces."
    ),
}


def file_mode(kind: str) -> FileMode:
    return FILE_MODES[get(kind).name]

#: Live documents: artifacts drafted from one record which one they were drafted
#: from, but are never held stale against it. The memorandum is edited for the
#: life of the engagement; an auditor tidying a paragraph used to mark the
#: cycle, the matrix and everything tested against them out of date. Bringing
#: the plan into line with an edited memorandum is a request
#: (``planning.rcm_revised``), not a staleness. Readiness and the generic
#: currency of every listed artifact both read this one set.
LIVE_REFS: frozenset[str] = frozenset({"planning:apm"})


def get(name: str) -> ArtifactKind:
    """The declaration for a kind, or ``KeyError`` naming what is registered."""

    try:
        return KIND_BY_NAME[str(name)]
    except KeyError:
        raise KeyError(
            f"Unregistered artifact kind '{name}'. Registered: {', '.join(KIND_BY_NAME)}."
        ) from None


def is_registered(name: str) -> bool:
    return str(name) in KIND_BY_NAME


def indexed_kinds() -> tuple[str, ...]:
    return tuple(kind.name for kind in KINDS if kind.indexed)


def owner_of(path: str) -> str | None:
    """The kind, or ``runtime``, that claims a workspace-relative path.

    The deepest declared path wins, so ``Findings/.consolidation`` belongs to
    the suggestion sets rather than to the findings register around it.
    """

    target = str(path).strip("/")
    best: tuple[int, str] | None = None
    claims = [
        *((declared, kind.name) for kind in KINDS for declared in kind.storage),
        *((declared, "runtime") for declared in RUNTIME_PATHS),
    ]
    for declared, owner in claims:
        if target == declared or target.startswith(declared + "/"):
            if best is None or len(declared) > best[0]:
                best = (len(declared), owner)
    return best[1] if best else None


def is_claimed(path: str) -> bool:
    """Whether a path is owned, or is a folder holding only claimed paths.

    ``Planning`` itself belongs to no one kind — the memorandum, the matrix and
    the revision records share it — but nothing in it is unclaimed.
    """

    target = str(path).strip("/")
    if owner_of(target) is not None:
        return True
    declared = [
        *(item for kind in KINDS for item in kind.storage),
        *RUNTIME_PATHS,
    ]
    return any(item.startswith(target + "/") for item in declared)


def _validate_file_modes() -> None:
    names = set(KIND_BY_NAME)
    if set(FILE_MODES) != names:
        missing = sorted(names - set(FILE_MODES))
        extra = sorted(set(FILE_MODES) - names)
        raise RuntimeError(
            f"Every kind declares its file mode exactly once: missing {missing}, unknown {extra}."
        )
    for name, mode in FILE_MODES.items():
        if mode.mode not in FILE_MODE_VALUES:
            raise RuntimeError(f"Kind '{name}' has unknown file mode '{mode.mode}'.")
        if mode.mode in ("native", "projected") and mode.grain not in FILE_GRAINS:
            raise RuntimeError(f"Kind '{name}' is a file and needs a grain.")
        if mode.mode in ("native", "projected") and mode.folder not in dict(FOLDERS):
            raise RuntimeError(f"Kind '{name}' is a file and needs a folder of the folder view.")
        if mode.mode not in ("native", "projected") and mode.folder:
            raise RuntimeError(f"Only a file kind sits in a folder ('{name}').")
        if mode.mode == "member":
            holder = FILE_MODES.get(str(mode.of))
            if holder is None or holder.mode not in ("native", "projected"):
                raise RuntimeError(f"Member kind '{name}' must sit in a file kind, not '{mode.of}'.")
        elif mode.of:
            raise RuntimeError(f"Only a member kind names the kind whose file holds it ('{name}').")


def _validate() -> None:
    names = [kind.name for kind in KINDS]
    if len(names) != len(set(names)):
        raise RuntimeError("Artifact kinds are declared twice.")
    claimed: dict[str, str] = {}
    for kind in KINDS:
        if kind.shape not in SHAPES:
            raise RuntimeError(f"Kind '{kind.name}' has unknown shape '{kind.shape}'.")
        if kind.origin not in ORIGINS:
            raise RuntimeError(f"Kind '{kind.name}' has unknown origin '{kind.origin}'.")
        if kind.model_view not in MODEL_VIEWS:
            raise RuntimeError(f"Kind '{kind.name}' has unknown model view '{kind.model_view}'.")
        if (kind.shape == "member") != bool(kind.parent):
            raise RuntimeError(f"Kind '{kind.name}': a member names its parent, and only a member does.")
        if kind.parent and kind.parent not in names:
            raise RuntimeError(f"Kind '{kind.name}' names unknown parent '{kind.parent}'.")
        if kind.shape == "bundle" and not kind.bundle_label:
            raise RuntimeError(f"Bundle kind '{kind.name}' has no bundle label.")
        for path in kind.storage:
            if path in claimed or path in RUNTIME_PATHS:
                raise RuntimeError(f"Path '{path}' is claimed twice.")
            claimed[path] = kind.name


_validate()
_validate_file_modes()


__all__ = [
    "KINDS",
    "FILE_MODES",
    "FOLDERS",
    "FileMode",
    "KIND_BY_NAME",
    "LIVE_REFS",
    "MODEL_VIEWS",
    "ORIGINS",
    "RUNTIME_PATHS",
    "SHAPES",
    "ArtifactKind",
    "get",
    "file_mode",
    "indexed_kinds",
    "is_claimed",
    "is_registered",
    "owner_of",
]
