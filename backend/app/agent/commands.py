"""Structured command registry.

A command is an explicit, named shortcut to a registered goal template
(:data:`routing.GOAL_TEMPLATES`) — the deterministic counterpart to the
ask/act and workflow/action classifiers. It is resolved outright, never
guessed, in three ways:

* A slash-prefixed message (``/generate apm``) always resolves to a command
  and nothing else — it never enters ask/act classification. An unrecognized
  slash is reported back rather than silently falling through.
* A structured caller (a tab button, a shortcut chip) can pass the command id
  directly, bypassing text matching entirely.
* A free-typed message that *is* one of a command's ``phrases`` — the whole
  message, not a fragment of it — resolves without a model turn. Matching is
  deliberately whole-message: "generate the audit report" is the command,
  while "tell me about the audit report" is a question that merely mentions
  it. Anything else goes to the assistant's tool loop, which decides for
  itself whether to answer or to start a run.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Command:
    id: str
    goal_template: str | None
    label: str
    # Exact-match names accepted after "/". Matched after normalization, so
    # spacing, hyphens, and underscores are interchangeable. The first alias
    # is the canonical name shown in the composer's autocomplete.
    slash: tuple[str, ...]
    # Local commands are answered by the chat layer and never start a
    # model-backed run. They may still appear in the same slash-command menu.
    local_handler: str | None = None
    description: str = ""
    # Complete messages that mean this command and nothing else. Matched
    # whole-message, never as a substring, so a phrase can be an ordinary
    # imperative without swallowing questions that mention the same artifact.
    phrases: tuple[str, ...] = ()
    # Whether the slash command accepts trailing instruction text after the
    # command name (e.g. ``/revise rcm merge duplicate vendor risks``).
    accepts_arguments: bool = False
    # Workspace kinds where this command is available.
    workspace_kinds: tuple[str, ...] = ("audit",)


COMMANDS: dict[str, Command] = {
    command.id: command for command in (
        Command(
            "full_audit", "full_audit_working_draft", "Full audit",
            slash=("full audit", "audit"),
            description="Execute RCM-linked tests through an evidence-linked report working draft.",
            phrases=(
                "run the full audit", "do the full audit", "complete the audit",
                "prepare a full audit working draft",
            ),
        ),
        Command(
            "plan", "planning", "Plan the engagement",
            slash=("plan", "planning"),
            description="Prepare or improve engagement planning and the RCM tests that cover it.",
            phrases=(
                "plan the audit", "plan the engagement", "prepare planning",
                "prepare the engagement planning",
            ),
        ),
        Command(
            "generate_apm", "apm_only", "Generate APM",
            slash=("generate apm", "apm"),
            # Not "revise": this drafts a memorandum that is missing or out of
            # date and leaves a current one exactly as it is. Saying "revise"
            # here had the old chat coordinator start it for "shorten the memo", which
            # then ran, found nothing to do, and reported success.
            description=(
                "Draft the audit planning memorandum, or redraft it after its "
                "planning context changed. Leaves a current memorandum as it "
                "is; to change one, use revise_apm."
            ),
            phrases=(
                "generate the apm", "draft the apm", "update the apm",
                "generate the audit planning memorandum",
            ),
        ),
        Command(
            "generate_rcm", "rcm_only", "Generate RCM",
            slash=("generate rcm", "rcm"),
            description=(
                "Draft the risk and control matrix, or redraft it after the "
                "memorandum changed. Leaves a current matrix as it is; to "
                "change one, use revise_rcm."
            ),
            phrases=(
                "generate the rcm", "draft the rcm", "update the rcm",
                "generate the risk and control matrix",
            ),
        ),
        # The auditor's message is the revision's instruction, so these are
        # started from a sentence that says what to change, and match no
        # phrase: a bare "revise the rcm" asks nothing in particular.
        Command(
            "revise_apm", "apm_revision", "Revise APM",
            slash=("revise apm",),
            description=(
                "Change the existing audit planning memorandum as the message "
                "says — rewrite, shorten or correct sections. The message itself "
                "is the instruction."
            ),
            accepts_arguments=True,
        ),
        Command(
            "revise_rcm", "rcm_revision", "Revise RCM",
            slash=("revise rcm",),
            description=(
                "Change the existing risk and control matrix as the message says "
                "— shorten it, merge or retire rows, reword risks or controls. "
                "The message itself is the instruction."
            ),
            accepts_arguments=True,
        ),
        Command(
            "draft_findings", "finding_draft", "Draft findings",
            slash=("draft findings", "findings"),
            description="Draft evidence-linked findings for the selected observation or risk.",
            phrases=(
                "draft the findings", "draft eligible findings",
                "draft all eligible findings",
            ),
        ),
        Command(
            "consolidate_findings", "finding_consolidation", "Review findings for consolidation",
            slash=("consolidate findings", "consolidation"),
            description="Propose which exception observations report one issue, so each issue is drafted as one finding.",
            phrases=(
                "consolidate the findings", "review the findings for consolidation",
                "suggest finding consolidations",
            ),
        ),
        Command(
            "generate_report", "report", "Generate report",
            slash=("generate report", "report"),
            description="Prepare evidence-linked audit report working content and run quality checks.",
            phrases=(
                "generate the report", "generate the audit report",
                "draft the report", "draft the audit report",
            ),
        ),
        Command(
            "analyze_data", "data_analysis", "Analyze data",
            slash=("analyze data", "data analysis"),
            description="Analyse available structured data and preserve useful validated work.",
            phrases=("analyze the data", "analyse the data", "explore the data"),
        ),
        Command(
            "run_analyses", "analysis_execution", "Run saved analyses",
            slash=("run analyses", "analysis execution"),
            description="Execute the saved analysis procedures and record their results.",
            phrases=(
                "run the saved analyses", "run the analyses", "run all analyses",
                "execute the saved analyses", "refresh the analysis results",
            ),
        ),
        Command(
            "relate_tables", "table_relationships", "Relate tables",
            slash=("relate tables", "table relationships"),
            description="Infer table relationships and materialize supported joins.",
            phrases=(
                "relate the tables", "join the tables",
                "infer the table relationships",
            ),
        ),
        Command(
            "analyze_documents", "document_analysis", "Analyze documents",
            slash=("analyze documents", "analyse documents", "document analysis"),
            description="Analyse the documents in scope.",
            workspace_kinds=("audit", "audit_plan"),
            phrases=(
                "analyze the documents", "analyse the documents",
                "summarize the documents", "summarise the documents",
            ),
        ),
        # Named for the two-pass flow that no longer exists: a test was drafted,
        # then a second pass wrote its executable specification. ``tests.specified``
        # now writes the plan and the executable part — Polars steps for a Data
        # Test, items and checks for a Document Test — in one commit, so this
        # command requests exactly the generation the RCM rows still need. The
        # id and goal template keep their names because runs, chats, and the
        # tab button are stored against them; the words an auditor reads say
        # what actually runs, so a button can no longer promise a pass whose
        # only possible answer is "nothing needed doing".
        Command(
            "prepare_document_tests", "document_test_preparation", "Draft missing tests",
            slash=("prepare document tests", "prepare tests"),
            description="Draft the executable tests the RCM rows still need, Document Tests included.",
            phrases=("prepare the document tests", "prepare document tests"),
        ),
        Command(
            "run_document_tests", "document_test_execution", "Run document tests",
            slash=("run document tests", "run tests"),
            description="Execute the Document Tests in scope.",
            phrases=(
                "run the document tests", "run document tests",
                "run all document tests", "run all the document tests",
                "execute the document tests", "execute all document tests",
            ),
        ),
        # The chat's counterpart of the Data Tests page's Run all button, and
        # handled the way that button is: every Data Test is executed locally in
        # Polars through ``data_tests.run_all``. A Data Test is a computation
        # over rows already on this machine, so a model turn adds nothing to
        # running one — routed to the steering loop instead, "run all data
        # tests" spent ten turns to run a guessed subset one action at a time.
        Command(
            "run_data_tests", None, "Run data tests",
            slash=("run data tests",), local_handler="run_data_tests",
            description="Run every Data Test locally and record its result, without using the model.",
            phrases=(
                "run the data tests", "run data tests", "run all data tests",
                "run all the data tests", "execute the data tests",
                "execute all data tests", "rerun the data tests",
                "rerun all data tests",
            ),
        ),
        Command(
            "status", None, "Audit status",
            slash=("status",), local_handler="status",
            description="Show the current status without using the model.",
            workspace_kinds=("audit", "audit_plan"),
        ),
        Command(
            "revise_risk", "risk_revision", "Revise risk assessment",
            slash=("revise risk", "risk revision"),
            description=(
                "Propose top-down risk drivers and unit score revisions from what "
                "changed this year. The message itself is the instruction."
            ),
            accepts_arguments=True,
            workspace_kinds=("audit_plan",),
        ),
    )
}


def _normalize(text: str) -> str:
    # Trailing punctuation is presentation, not meaning: "plan the audit." is
    # the same request as "plan the audit".
    return re.sub(r"[\s_-]+", " ", text.strip().rstrip(".!").casefold()).strip()


_SLASH_INDEX: dict[str, Command] = {
    _normalize(alias): command for command in COMMANDS.values() for alias in command.slash
}

_PHRASE_INDEX: dict[str, Command] = {}
for _command in COMMANDS.values():
    for _phrase in _command.phrases:
        _key = _normalize(_phrase)
        # Two commands claiming one phrase would make the winner depend on
        # registration order, which is exactly the ambiguity whole-message
        # matching exists to remove.
        if _PHRASE_INDEX.setdefault(_key, _command) is not _command:
            raise RuntimeError(f"Command phrase '{_phrase}' is claimed by two commands.")


_ARGUMENT_PATTERNS: tuple[tuple[re.Pattern[str], Command], ...] = tuple(
    (
        re.compile(
            r"^\s*"
            + r"[\s_-]+".join(re.escape(part) for part in _normalize(alias).split())
            + r"(?:\s+(?P<arg>.+))?\s*$",
            re.IGNORECASE | re.DOTALL,
        ),
        command,
    )
    for command in COMMANDS.values()
    if command.accepts_arguments
    for alias in sorted(command.slash, key=lambda item: len(_normalize(item)), reverse=True)
)


def is_slash(content: str) -> bool:
    return content.strip().startswith("/")


def _allowed(command: Command | None, workspace_kind: str | None) -> Command | None:
    if command is None:
        return None
    if workspace_kind and workspace_kind not in command.workspace_kinds:
        return None
    return command


def parse_slash(content: str, *, workspace_kind: str | None = None) -> tuple[Command | None, str]:
    """Resolve a slash-prefixed message into ``(command, argument_text)``.

    Commands with ``accepts_arguments=True`` accept trailing instruction prose
    after their name (for example ``/revise rcm merge rows 3 and 4``). Every
    other slash command still matches the whole message only.
    """

    stripped = content.strip()
    if not stripped.startswith("/"):
        return None, ""
    raw_body = stripped[1:]
    exact = _allowed(_SLASH_INDEX.get(_normalize(raw_body)), workspace_kind)
    if exact is not None:
        return exact, ""
    for pattern, command in _ARGUMENT_PATTERNS:
        if _allowed(command, workspace_kind) is None:
            continue
        match = pattern.match(raw_body)
        if match is not None:
            return command, str(match.group("arg") or "").strip()
    return None, ""


def match_slash(content: str, *, workspace_kind: str | None = None) -> Command | None:
    """Resolve a slash-prefixed message to its command, or ``None`` if unknown."""

    command, _argument = parse_slash(content, workspace_kind=workspace_kind)
    return command


def match_phrase(content: str, *, workspace_kind: str | None = None) -> Command | None:
    """Resolve a message that *is* one known command phrase, or ``None``.

    Whole-message only. "generate the audit report" is the command; "tell me
    about the audit report" is a question that mentions it, and belongs to the
    assistant's tool loop rather than to a run started without a model turn.
    """

    return _allowed(_PHRASE_INDEX.get(_normalize(content)), workspace_kind)


def for_workspace_kind(workspace_kind: str = "audit") -> list[Command]:
    return [c for c in COMMANDS.values() if workspace_kind in c.workspace_kinds]


def help_text(*, workspace_kind: str | None = None) -> str:
    items = for_workspace_kind(workspace_kind) if workspace_kind else list(COMMANDS.values())
    return ", ".join(f"/{command.slash[0]}" for command in items)


def list_for_ui(*, workspace_kind: str = "audit") -> list[dict]:
    """The registry projected for the composer's slash-command autocomplete."""

    return [
        {
            "id": command.id,
            "slash": command.slash[0],
            "label": command.label,
            "description": command.description,
            "accepts_arguments": command.accepts_arguments,
        }
        for command in for_workspace_kind(workspace_kind)
    ]
