"""Narration: the run state an auditor actually reads.

These tests pin the projection, not the prose. What matters is that a blocked
unit becomes a question with a suggested command, that a run ends by saying
something, and that no capability id or unit error code reaches a surface the
auditor reads.
"""

import re

import pytest

from app import assistant_chats
from app.agent import base, narration, routing, runner, store, workflow
from app.workspaces import write_json_atomic


def _run(status="completed_with_open_items", stages=None, **fields):
    return {
        "id": "20260726-000000-aaaaaa",
        "workspace_id": "ws",
        "schema_version": 3,
        "engine": "workflow",
        "kind": "audit",
        "mode": "auto",
        "status": status,
        "created": "2026-07-26T00:00:00+00:00",
        "started": "2026-07-26T00:00:00+00:00",
        "finished": "2026-07-26T00:01:00+00:00",
        "command": {"id": "cmd_1", "source": "chat", "text": "generate the apm"},
        "plan": {"stages": []},
        "actions": [],
        "approvals": [],
        "interactions": [],
        "messages": [],
        "narration": [],
        "warnings": [],
        "findings": [],
        "usage": {},
        "summary_markdown": "# Audit workflow summary\n\n- Open workflow units: 1\n",
        "error": None,
        "workflow": {"stages": stages or [], "requested_outcomes": [], "next_outcomes": []},
        **fields,
    }


def _stage(status="succeeded", units=(), title="Document analysis", stage_id="document_analysis"):
    return {
        "id": stage_id,
        "capability": "documents.analysis_generated",
        "title": title,
        "status": status,
        "units": list(units),
        "started_at": "2026-07-26T00:00:00+00:00",
        "finished_at": "2026-07-26T00:00:12+00:00",
    }


def _unit(status="succeeded", error=None, title="Consolidate analysis — org_chart", unit_id="u1"):
    return {"id": unit_id, "title": title, "status": status, "error": error, "attempts": 1}


# --------------------------------------------------------------------------- #
# Blockers
# --------------------------------------------------------------------------- #
def test_stopped_unit_becomes_a_question_with_a_runnable_answer():
    run = _run(stages=[_stage("review_required", [
        _unit(),
        _unit("awaiting_confirmation", "document_has_no_extractable_text", unit_id="u2"),
    ])])
    blockers = narration.blockers(run)
    assert len(blockers) == 1
    blocker = blockers[0]
    assert blocker["subject"] == "org_chart"
    assert "no text I can read" in blocker["message"]
    assert blocker["code"] not in blocker["message"]
    # Suggestions are ordinary commands, so answering one needs no new endpoint.
    assert [item["label"] for item in blocker["suggestions"]] == [
        "Skip it and continue",
        "Try again with OCR",
    ]
    assert blocker["suggestions"][0]["command"] == (
        "Skip org_chart and continue with the remaining work."
    )


def test_unmapped_error_code_still_reads_as_a_sentence():
    run = _run(stages=[_stage("failed", [_unit("failed", "some_new_unmapped_code")])])
    blocker = narration.blockers(run)[0]
    assert blocker["severity"] == "failed"
    assert "some new unmapped code" in blocker["message"]
    # The raw identifier never appears; a document literally named org_chart
    # still does, because that is the auditor's own filename.
    assert "some_new_unmapped_code" not in blocker["message"]
    # The identity is still recoverable for support, just not as the message.
    assert blocker["code"] == "some_new_unmapped_code"


@pytest.mark.parametrize("code", [".", "_", "___", "documents."])
def test_a_code_that_reduces_to_nothing_does_not_leave_a_dangling_sentence(code):
    """`humanize` strips domains and separators, so some codes reduce to "".

    Those produced "Run document test — Vendor master periodic review stopped:
    ." on screen: a sentence whose reason was a bare full stop.
    """
    run = _run(stages=[_stage("review_required", [_unit("blocked", code)])])
    blocker = narration.blockers(run)[0]

    assert "stopped:" not in blocker["message"]
    assert blocker["message"].endswith("needs your input before it can continue.")
    assert ": ." not in blocker["message"]
    assert blocker["code"] == code


def test_an_error_code_that_is_a_sentence_survives_into_the_message():
    """A code ending in a full stop used to vanish and take the reason with it.

    `humanize` strips the domain off ``documents.analysis_generated`` with a
    ``rsplit(".", 1)``. Applied to "A population may read at most 20 fields."
    that returns "", so the auditor was shown "…needs your input before it can
    continue." — a prompt for input, about a step that had simply failed a
    stated limit, with no way to learn which limit.
    """
    code = "A population may read at most 20 fields."
    run = _run(stages=[_stage("test_specs", [_unit("failed", code)])])
    blocker = narration.blockers(run)[0]

    assert code[:-1] in blocker["message"]
    assert "needs your input" not in blocker["message"]
    # The code brings its own full stop; the sentence must not add a second.
    assert not blocker["message"].endswith("..")
    assert blocker["severity"] == "failed"


def test_underscores_inside_a_sentence_are_left_alone():
    """Underscores separate words in an id and sit inside names in prose."""
    code = "'expense_category' is not a field of the 'payment_voucher' schema."
    run = _run(stages=[_stage("test_specs", [_unit("failed", code)])])

    assert "expense_category" in narration.blockers(run)[0]["message"]


def test_units_stopped_for_one_reason_group_into_one_question():
    run = _run(stages=[_stage("review_required", [
        _unit("awaiting_confirmation", "document_has_no_extractable_text", "Consolidate analysis — a", "u1"),
        _unit("awaiting_confirmation", "document_has_no_extractable_text", "Consolidate analysis — b", "u2"),
    ])])
    blockers = narration.blockers(run)
    assert len(blockers) == 1
    assert blockers[0]["unit_ids"] == ["u1", "u2"]
    assert blockers[0]["message"] == (
        "A and b have no text I can read — they are most likely scans or images."
    )


def test_a_grouped_review_describes_every_subject_not_the_first():
    """Run ``aa7d7c`` announced two documents and then described only one."""
    run = _run(stages=[_stage("review_required", [
        _unit("awaiting_confirmation", "analysis_coverage_is_partial", "Consolidate analysis — Outsourcing SOP", "u1"),
        _unit("awaiting_confirmation", "analysis_coverage_is_partial", "Consolidate analysis — Outsourcing policy", "u2"),
    ])])
    [blocker] = narration.blockers(run)

    assert blocker["message"] == (
        "Only part of each of Outsourcing SOP and Outsourcing policy reached its"
        " summary — some pages were left out."
    )
    closing = narration.closing_text(run)
    assert "1 item is waiting on your review" in closing
    assert "only part of Outsourcing SOP reached" not in closing


def test_an_uncatalogued_group_states_the_shared_reason():
    run = _run(stages=[_stage("test_specs", [
        _unit("failed", "schema_mismatch", "Write test — R1", "u1"),
        _unit("failed", "schema_mismatch", "Write test — R2", "u2"),
    ])])
    [blocker] = narration.blockers(run)

    assert blocker["message"] == "2 steps stopped for the same reason (R1 and R2): schema mismatch."


# --------------------------------------------------------------------------- #
# A stage that stopped before it expanded a unit
# --------------------------------------------------------------------------- #
def _instructionless_revision():
    """Run ``135654-04fc91``: a suggestion chip started ``risk.revised`` with no
    instruction, and the stage went queued → running → blocked in a millisecond."""
    stage = {
        "id": "risk_revised",
        "capability": "risk.revised",
        "title": "Risk assessment revision",
        "status": "blocked",
        "units": [],
        "started_at": "2026-12-10T13:56:54+00:00",
        "finished_at": "2026-12-10T13:56:54+00:00",
        "readiness_before": {
            "state": "missing",
            "reasons": ["Provide an instruction describing what changed this year."],
        },
    }
    run = _run(stages=[stage])
    run["workflow"]["next_outcomes"] = ["risk.revised"]
    return run, stage


def test_a_stage_blocked_before_any_unit_is_an_open_item():
    run, _stage_record = _instructionless_revision()
    [blocker] = narration.blockers(run)

    assert blocker["message"] == (
        "Risk assessment revision could not start: provide an instruction"
        " describing what changed this year."
    )


def test_a_stage_blocked_before_any_unit_is_not_reported_as_nothing_to_do():
    run, _stage_record = _instructionless_revision()
    closing = narration.closing_text(run)

    assert "Nothing needed doing" not in closing
    assert "I couldn't commit anything on this pass." in closing
    assert "pick up with revised" not in closing


def test_a_stage_blocked_before_any_unit_keeps_its_reason_once_started():
    # ``started_at`` is stamped on the momentary ``running`` transition, so it
    # cannot be what decides whether the readiness reason is shown.
    _run_record, stage = _instructionless_revision()

    assert "Provide an instruction describing what changed this year." in (
        narration.stage_settled(stage)
    )


def test_a_stage_blocked_by_its_prerequisites_is_not_its_own_question():
    run, stage = _instructionless_revision()
    downstream = {**stage, "id": "after", "title": "Later", "blocked_by": ["risk_revised"]}
    run["workflow"]["stages"].append(downstream)

    assert [item["stage_id"] for item in narration.blockers(run)] == ["risk_revised"]


def test_continue_names_the_stage_not_the_tail_of_its_id():
    run = _run(stages=[{
        "id": "risk_revised", "capability": "risk.revised",
        "title": "Risk assessment revision", "status": "queued", "units": [],
    }])
    run["workflow"]["next_outcomes"] = ["risk.revised"]

    assert "pick up with risk assessment revision." in narration.closing_text(run)


# --------------------------------------------------------------------------- #
# Closing turn
# --------------------------------------------------------------------------- #
def test_a_run_that_produced_and_blocked_says_both():
    run = _run(stages=[
        _stage("succeeded", [_unit(), _unit(unit_id="u2")], "Document chunk analysis", "chunks"),
        _stage("review_required", [_unit("awaiting_confirmation", "document_has_no_extractable_text", unit_id="u3")]),
    ])
    text = narration.closing_text(run)
    assert text.startswith("Done — document chunk analysis (2 items).")
    assert "1 thing needs a decision from you — the options are below." in text
    # The blocker card states the question and offers the answers; repeating the
    # sentence here would print it twice, adjacent, on the same screen.
    assert "org_chart has no text I can read" not in text


def test_a_run_that_committed_nothing_but_is_blocked_does_not_claim_nothing_was_needed():
    run = _run(stages=[_stage("review_required", [
        _unit("awaiting_confirmation", "document_has_no_extractable_text"),
    ])])
    text = narration.closing_text(run)
    assert "Nothing needed doing" not in text
    assert text.startswith("I couldn't commit anything")


def test_a_failed_run_leads_with_the_reason_and_offers_a_way_forward():
    run = _run("failed", error="The model did not return usable JSON.")
    text = narration.closing_text(run)
    assert text.startswith("I couldn't finish this one.")
    assert "The model did not return usable JSON." in text
    assert "retry" in text


def test_closing_text_never_leaks_a_capability_id():
    run = _run(stages=[_stage("succeeded", [_unit()])])
    run["workflow"]["next_outcomes"] = ["planning.apm_ready"]
    run["status"] = "completed_with_open_items"
    text = narration.closing_text(run)
    assert "planning.apm_ready" not in text
    assert "apm ready" in text


# --------------------------------------------------------------------------- #
# Auto mode
# --------------------------------------------------------------------------- #
def test_auto_mode_skips_an_unreadable_document_instead_of_asking():
    from app.agent import documents_execution
    from app.agent.executors.documents import DOCUMENT_TEXT_UNAVAILABLE

    class Fake:
        run = {"workflow": {"scope": {"permission_mode": False}}, "narration": []}
        emit = staticmethod(lambda *_: None)
        _title = staticmethod(lambda document_id: "org_chart")

    result = documents_execution.DocumentWorkflowExecution._unreadable_document(Fake(), "doc_1")
    assert result.status == "skipped"
    # The code is retained: the reason a document contributed nothing stays on
    # the record even though nobody was asked about it.
    assert result.error == DOCUMENT_TEXT_UNAVAILABLE
    assert "Skipped org_chart" in Fake.run["narration"][0]["text"]


def test_permission_mode_still_asks_about_an_unreadable_document():
    from app.agent import documents_execution

    class Fake:
        run = {"workflow": {"scope": {"permission_mode": True}}, "narration": []}
        emit = staticmethod(lambda *_: None)
        _title = staticmethod(lambda document_id: "org_chart")

    result = documents_execution.DocumentWorkflowExecution._unreadable_document(Fake(), "doc_1")
    assert result.status == "awaiting_confirmation"
    assert Fake.run["narration"] == []


def test_a_skipped_document_is_reported_and_is_not_a_blocker():
    run = _run("completed", stages=[_stage("succeeded", [
        _unit(title="Consolidate analysis — minutes", unit_id="u1"),
        _unit("skipped", "document_has_no_extractable_text", unit_id="u2"),
    ])])
    assert narration.blockers(run) == []
    assert assistant_chats._run_projection(run)["pending_attention"] is False
    text = narration.closing_text(run)
    # Auto mode decided on the auditor's behalf, so the decision is stated.
    assert "I skipped org_chart — it has no text I can read" in text


def test_a_run_that_only_skipped_does_not_claim_nothing_was_needed():
    run = _run("completed", stages=[_stage("succeeded", [
        _unit("skipped", "document_has_no_extractable_text", unit_id="u1"),
    ])])
    assert "Nothing needed doing" not in narration.closing_text(run)


# --------------------------------------------------------------------------- #
# Writing
# --------------------------------------------------------------------------- #
def test_note_and_say_append_and_publish():
    run = _run()
    events = []
    narration.note(run, lambda type_, data: events.append((type_, data)), "Working on it")
    narration.say(run, lambda type_, data: events.append((type_, data)), "All done.")
    assert [item[0] for item in events] == ["narration", "message"]
    assert run["narration"][0]["text"] == "Working on it"
    assert run["messages"][0] == {
        "role": "agent",
        "content": "All done.",
        "at": run["messages"][0]["at"],
    }


def test_narration_log_is_capped():
    run = _run()
    for index in range(narration.NARRATION_LIMIT + 25):
        narration.note(run, lambda *_: None, f"line {index}")
    assert len(run["narration"]) == narration.NARRATION_LIMIT
    assert run["narration"][-1]["text"] == f"line {narration.NARRATION_LIMIT + 24}"


def test_say_ignores_empty_text():
    run = _run()
    assert narration.say(run, lambda *_: None, "   ") is None
    assert run["messages"] == []


def test_milestone_is_structured_bounded_and_idempotent():
    run = _run()
    events = []
    payload = {
        "capability": "analysis.executed",
        "stage_id": "analysis_execution",
        "status": "completed_with_issues",
        "headline": "Data analysis complete",
        "summary": "Analyzed two scoped tables.",
        "metrics": [{"label": f"Metric {index}", "value": index} for index in range(12)],
        "highlights": [
            {
                "severity": "warning",
                "label": f"Issue {index}",
                "detail": "Potential exception rows.",
                "artifact_ref": f"analysis:a{index}",
            }
            for index in range(6)
        ],
        "artifact_refs": ["analysis:a1", "analysis:a1", "analysis:a2"],
    }
    first = narration.milestone(
        run, lambda type_, data: events.append((type_, data)), **payload
    )
    second = narration.milestone(
        run, lambda type_, data: events.append((type_, data)), **payload
    )

    assert first is not None and second is None
    assert len(run["milestones"]) == 1
    assert len(first["metrics"]) == 8
    assert len(first["highlights"]) == 3
    assert first["artifact_refs"] == ["analysis:a1", "analysis:a2"]
    assert [item[0] for item in events] == ["milestone"]


def test_a_milestone_carries_a_tally_only_where_a_stage_fills_one():
    """The channel is absent from a milestone that does not use it.

    Its id is the hash of its body, and a stage that settled before the channel
    existed has to replay to the same id — an empty `stats` key in every body
    would renumber every milestone in the product and file each of them again.
    """
    graded, plain = _run(), _run()
    payload = {
        "capability": "planning.rcm_ready",
        "stage_id": "rcm",
        "status": "completed",
        "headline": "Risk and control matrix ready",
        "summary": "10 rows covering 7 processes.",
    }

    with_tally = narration.milestone(
        graded, lambda type_, data: None,
        stats=[{"label": "critical", "value": 1, "severity": "error"}],
        **payload,
    )
    without = narration.milestone(plain, lambda type_, data: None, **payload)

    assert with_tally["stats"] == [
        {"label": "critical", "value": 1, "severity": "error"}
    ]
    assert "stats" not in without
    # A different distribution is a different milestone, not a replay of one.
    assert with_tally["id"] != without["id"]


def test_a_tally_is_bounded_like_every_other_milestone_channel():
    entry = narration.milestone(
        _run(), lambda type_, data: None,
        capability="planning.rcm_ready", stage_id="rcm", status="completed",
        headline="Risk and control matrix ready", summary="Rows drafted.",
        stats=[
            {"label": f"tier {index}", "value": index, "severity": "info"}
            for index in range(9)
        ],
    )

    assert len(entry["stats"]) == 6


# --------------------------------------------------------------------------- #
# Projection
# --------------------------------------------------------------------------- #
def test_projection_prefers_the_agents_own_words_over_a_markdown_heading():
    run = _run(stages=[_stage("succeeded", [_unit()])])
    run["messages"] = [{"role": "agent", "content": "Done — document analysis.", "at": run["finished"]}]
    projection = assistant_chats._run_projection(run)
    assert projection["summary_line"] == "Done — document analysis."
    assert not projection["summary_line"].startswith("#")


def test_projection_derives_a_sentence_for_runs_recorded_before_narration():
    run = _run("completed", stages=[_stage("succeeded", [_unit()])])
    projection = assistant_chats._run_projection(run)
    assert projection["summary_line"].startswith("Done — document analysis")
    assert projection["status_label"] == "Done"


def test_a_silently_blocked_unit_now_raises_attention():
    run = _run(stages=[_stage("review_required", [
        _unit("awaiting_confirmation", "document_has_no_extractable_text"),
    ])])
    # No approval and no typed interaction: this is exactly the shape that used
    # to end a run with an unanswered question and no signal anywhere.
    assert run["approvals"] == [] and run["interactions"] == []
    projection = assistant_chats._run_projection(run)
    assert projection["pending_attention"] is True
    assert len(projection["blockers"]) == 1


def test_review_items_are_stated_in_full_because_they_get_no_card():
    run = _run(stages=[_stage("review_required", [
        _unit("awaiting_confirmation", "generated_analysis_awaits_auditor_review"),
    ])])
    text = narration.closing_text(run)
    assert "1 item is waiting on your review:" in text
    assert "needs your review before it can be used" in text


def test_review_only_items_do_not_demand_attention():
    run = _run(stages=[_stage("review_required", [
        _unit("awaiting_confirmation", "generated_analysis_awaits_auditor_review"),
    ])])
    projection = assistant_chats._run_projection(run)
    assert projection["pending_attention"] is False
    assert projection["blockers"][0]["severity"] == "review"
    assert projection["blockers"][0]["where"] == "documents"


def test_projection_carries_the_narration_tail_not_the_whole_log():
    run = _run()
    for index in range(30):
        narration.note(run, lambda *_: None, f"line {index}")
    projection = assistant_chats._run_projection(run)
    assert len(projection["narration"]) == 12
    assert projection["narration"][-1]["text"] == "line 29"


def test_chat_projects_durable_milestones_as_transcript_items(workspace_with_data):
    ws = workspace_with_data
    chat = assistant_chats.create_chat(ws)
    run = store.new_command_run(
        ws,
        "auto",
        {"source": "chat", "text": "analyze the data", "chat_id": chat["id"]},
    )
    narration.milestone(
        run,
        lambda *_: None,
        capability="analysis.executed",
        stage_id="analysis_execution",
        status="completed",
        headline="Data analysis complete",
        summary="Analyzed two scoped tables.",
    )
    store.save_run(ws, run)

    loaded = assistant_chats.get_chat(ws, chat["id"])
    milestones = [
        item for item in loaded["transcript"] if item["type"] == "milestone"
    ]
    assert len(milestones) == 1
    assert milestones[0]["milestone"]["headline"] == "Data analysis complete"


def test_a_milestone_and_the_handoff_it_shares_a_timestamp_with_are_one_turn(
    workspace_with_data,
):
    # Both are written in one breath, so they land in the same millisecond far
    # more often than not. Which sorts first no longer matters — the client
    # draws a turn's milestones above its answer (`agent/chatTurns.ts`) — but
    # both must belong to the run's turn, in the same order every time.
    ws = workspace_with_data
    chat = assistant_chats.create_chat(ws)
    run = store.new_command_run(
        ws,
        "auto",
        {"source": "chat", "text": "start planning", "chat_id": chat["id"]},
    )
    at = "2026-07-26T00:00:30.500+00:00"
    run["milestones"] = [{
        "id": "apm:completed:abc123", "capability": "planning.apm_ready",
        "stage_id": "apm", "status": "completed",
        "headline": "Audit planning memorandum ready", "summary": "Prepared it.",
        "metrics": [], "highlights": [], "artifact_refs": [],
        "summary_sha1": "abc123", "created_at": at,
    }]
    run["messages"] = [{
        "role": "agent",
        "content": "Revised the memorandum as asked: rewrote 2 sections.",
        "at": at,
    }]
    store.save_run(ws, run)

    first = assistant_chats.get_chat(ws, chat["id"])["transcript"]
    derived = [item for item in first if item.get("derived")]
    assert {item["type"] for item in derived} >= {"milestone", "message"}
    assert len({item.get("turn_id") for item in derived}) == 1
    again = assistant_chats.get_chat(ws, chat["id"])["transcript"]
    assert [item["id"] for item in again] == [item["id"] for item in first]


def test_a_finished_transcript_leaves_out_lines_runs_no_longer_say(workspace_with_data):
    """Heartbeats, handoffs and source-id reads stay on old runs, not in the chat."""
    ws = workspace_with_data
    chat = assistant_chats.create_chat(ws)
    run = store.new_command_run(
        ws, "auto", {"source": "chat", "text": "start planning", "chat_id": chat["id"]}
    )
    at = "2026-07-26T00:00:30.500+00:00"
    kept = "I couldn't commit anything on this pass."
    run["messages"] = [
        {"role": "agent", "at": at, "content": "Still generating RCM tests — this is taking longer than usual."},
        {"role": "agent", "at": at, "content": "Analysis results is done — now working on analysis summary."},
        {"role": "agent", "at": at, "content": "Reading 101 frame maps, 21 nominations, and the analytics registry for Assertion register."},
        {"role": "agent", "at": at, "content": kept},
    ]
    store.save_run(ws, run)

    transcript = assistant_chats.get_chat(ws, chat["id"])["transcript"]
    said = [item["content"] for item in transcript if item.get("derived") and item["type"] == "message"]
    assert said == [kept]
    assert len(store.load_run(ws, run["id"])["messages"]) == 4


def test_deleting_a_chat_stops_the_runs_it_started(workspace_with_data):
    ws = workspace_with_data
    chat = assistant_chats.create_chat(ws)
    run = store.new_command_run(ws, "auto", {"source": "chat", "text": "generate the apm", "chat_id": chat["id"]})
    run["status"] = "interrupted"
    store.save_run(ws, run)

    assistant_chats.delete_chat(ws, chat["id"])

    stopped = store.load_run(ws, run["id"])
    assert stopped["status"] == "cancelled"
    assert stopped["cancellation"]["source"] == "chat_delete"


def test_a_run_whose_chat_was_deleted_stops_haunting_every_other_chat(workspace_with_data):
    ws = workspace_with_data
    orphan_chat = assistant_chats.create_chat(ws)
    orphan = store.new_command_run(ws, "auto", {"source": "chat", "text": "generate the apm", "chat_id": orphan_chat["id"]})
    orphan["status"] = "interrupted"
    store.save_run(ws, orphan)
    # Remove the directory without going through delete_chat, which is what a
    # crash — or any older build — leaves behind.
    import shutil

    shutil.rmtree(assistant_chats.chat_dir(ws, orphan_chat["id"]))

    fresh = assistant_chats.create_chat(ws)
    loaded = assistant_chats.get_chat(ws, fresh["id"])
    assert loaded["active_workspace_run"] is None
    assert loaded["transcript"] == []


def test_a_message_is_never_queued_onto_a_run_whose_chat_was_deleted(workspace_with_data):
    ws = workspace_with_data
    orphan_chat = assistant_chats.create_chat(ws)
    orphan = store.new_command_run(ws, "auto", {"source": "chat", "text": "generate the apm", "chat_id": orphan_chat["id"]})
    orphan["status"] = "interrupted"
    store.save_run(ws, orphan)
    import shutil

    shutil.rmtree(assistant_chats.chat_dir(ws, orphan_chat["id"]))

    # An orphan is resumable, so it used to answer _active_run and swallow every
    # later message as a pending command on a run that would never execute.
    assert assistant_chats._active_run(ws) is None


def test_a_run_started_without_a_chat_is_not_treated_as_orphaned(workspace_with_data):
    ws = workspace_with_data
    run = store.new_command_run(ws, "auto", {"source": "tab_button", "text": "generate the apm"})
    run["status"] = "executing"
    store.save_run(ws, run)

    chat = assistant_chats.create_chat(ws)
    loaded = assistant_chats.get_chat(ws, chat["id"])
    assert (loaded["active_workspace_run"] or {}).get("run_id") == run["id"]


def test_a_queued_command_card_does_not_repeat_the_message_it_came_from(workspace_with_data):
    ws = workspace_with_data
    # The queued projection is for a command waiting on a run this chat does not
    # own — otherwise the run has its own card in this transcript already.
    owner = assistant_chats.create_chat(ws)
    chat = assistant_chats.create_chat(ws)
    run = store.new_command_run(ws, "auto", {"source": "chat", "text": "generate the apm", "chat_id": owner["id"]})
    run["status"] = "executing"
    store.save_run(ws, run)
    text = "Skip org_chart and continue with the remaining work."
    record = assistant_chats._read(ws, chat["id"])
    record["messages"].append({
        "id": "msg_1", "ordinal": 1, "role": "user", "kind": "text", "content": text,
        "created_at": "2026-07-26T00:00:00+00:00", "state": "complete",
        "requested_intent": "act", "resolved_intent": "act", "reply_to_id": None,
        "artifact_ids": [], "error": None,
        "outcome": {"kind": "command_queued", "run_id": run["id"], "command_id": "cmd_1", "position": 2},
    })
    write_json_atomic(assistant_chats._chat_path(ws, chat["id"]), record)

    loaded = assistant_chats.get_chat(ws, chat["id"])
    card = next(item for item in loaded["transcript"] if item.get("type") == "run" and "command" in item["id"])
    assert card["title"] != text
    assert text not in card["current_activity"]
    assert "generate the apm" in card["current_activity"]
    assert card["status_label"] == "Queued"

    # A parent that ended without draining its queue leaves the command with
    # nothing to run it, so it must stop claiming it is still on its way.
    run["status"] = "failed"
    store.save_run(ws, run)
    reloaded = assistant_chats.get_chat(ws, chat["id"])
    stranded = next(item for item in reloaded["transcript"] if item.get("type") == "run" and "command" in item["id"])
    assert stranded["status_label"] == "Didn't run"
    assert "send it again" in stranded["current_activity"]


def test_a_queued_command_that_later_ran_shows_the_run_it_became(workspace_with_data):
    ws = workspace_with_data
    chat = assistant_chats.create_chat(ws)
    parent = store.new_command_run(ws, "auto", {"source": "chat", "text": "generate the apm", "chat_id": chat["id"]})
    parent["status"] = "completed"
    store.save_run(ws, parent)
    text = "Skip org_chart and continue with the remaining work."
    record = assistant_chats._read(ws, chat["id"])
    record["messages"].append({
        "id": "msg_started", "ordinal": 1, "role": "user", "kind": "text", "content": "generate the apm",
        "created_at": "2026-07-26T00:00:00+00:00", "state": "complete",
        "requested_intent": "act", "resolved_intent": "act", "reply_to_id": None,
        "artifact_ids": [], "error": None,
        "outcome": {"kind": "run_started", "run_id": parent["id"], "command_id": "cmd_0"},
    })
    record["messages"].append({
        "id": "msg_queued", "ordinal": 2, "role": "user", "kind": "text", "content": text,
        "created_at": "2026-07-26T00:01:00+00:00", "state": "complete",
        "requested_intent": "act", "resolved_intent": "act", "reply_to_id": None,
        "artifact_ids": [], "error": None,
        "outcome": {"kind": "command_queued", "run_id": parent["id"], "command_id": "cmd_1", "position": 1},
    })
    write_json_atomic(assistant_chats._chat_path(ws, chat["id"]), record)
    # The runner relaunches a drained command as a child run carrying the
    # queueing message's id.
    child = store.new_command_run(ws, "auto", {
        "source": "follow_up", "text": text, "chat_id": chat["id"], "source_message_id": "msg_queued",
    })
    child["status"] = "executing"
    store.save_run(ws, child)

    loaded = assistant_chats.get_chat(ws, chat["id"])
    cards = [item for item in loaded["transcript"] if item.get("type") == "run"]
    # One card per run, and the queued message resolves to the run it became —
    # not a "Didn't run" card contradicted by a live run further down.
    assert [card["run_id"] for card in cards] == [parent["id"], child["id"]]
    assert not any(":command:" in card["id"] for card in cards)
    assert cards[1]["source_message_id"] == "msg_queued"


def _queued_message(ws, chat_id: str, run_id: str, command_id: str) -> None:
    record = assistant_chats._read(ws, chat_id)
    record["messages"].append({
        "id": f"msg_{command_id}", "ordinal": 1, "role": "user", "kind": "text",
        "content": "Draft the findings.", "created_at": "2026-07-26T00:00:00+00:00",
        "state": "complete", "requested_intent": "act", "resolved_intent": "act",
        "reply_to_id": None, "artifact_ids": [], "error": None,
        "outcome": {"kind": "command_queued", "run_id": run_id, "command_id": command_id, "position": 2},
    })
    write_json_atomic(assistant_chats._chat_path(ws, chat_id), record)


def test_a_queued_command_handed_to_the_next_run_still_reads_as_queued(workspace_with_data):
    """The queue travels with the run that starts; the card follows it.

    Reading only the run it was first queued behind, the card said "Didn't
    run" the moment that run finished — for a command still waiting its turn.
    """

    ws = workspace_with_data
    owner = assistant_chats.create_chat(ws)
    chat = assistant_chats.create_chat(ws)
    first = store.new_command_run(ws, "auto", {"source": "chat", "text": "generate the apm", "chat_id": owner["id"]})
    second = store.new_command_run(ws, "auto", {"source": "chat", "text": "draft the rcm", "chat_id": owner["id"]})
    first["status"] = "completed"
    first["launched_commands"] = {"cmd_0": second["id"]}
    first["forwarded_commands"] = {"cmd_1": second["id"]}
    second["status"] = "executing"
    second["pending_commands"] = [{"id": "cmd_1", "text": "Draft the findings."}]
    store.save_run(ws, first)
    store.save_run(ws, second)
    _queued_message(ws, chat["id"], first["id"], "cmd_1")

    card = next(
        item for item in assistant_chats.get_chat(ws, chat["id"])["transcript"]
        if item.get("type") == "run" and ":command:" in item["id"]
    )
    assert card["status_label"] == "Queued"
    assert "draft the rcm" in card["current_activity"]


def test_a_command_held_when_its_run_was_stopped_reads_as_not_run(workspace_with_data):
    ws = workspace_with_data
    owner = assistant_chats.create_chat(ws)
    chat = assistant_chats.create_chat(ws)
    run = store.new_command_run(ws, "auto", {"source": "chat", "text": "generate the apm", "chat_id": owner["id"]})
    run["status"] = "cancelled"
    run["unrun_commands"] = [{"id": "cmd_1", "status": "not_run"}]
    store.save_run(ws, run)
    _queued_message(ws, chat["id"], run["id"], "cmd_1")

    card = next(
        item for item in assistant_chats.get_chat(ws, chat["id"])["transcript"]
        if item.get("type") == "run" and ":command:" in item["id"]
    )
    assert card["status_label"] == "Didn't run"


def _queued_card(ws, chat_id):
    return next(
        item for item in assistant_chats.get_chat(ws, chat_id)["transcript"]
        if item.get("type") == "run" and ":command:" in item["id"]
    )


def test_a_card_queued_behind_a_paused_run_says_what_will_start_it(workspace_with_data):
    """B44: the card inherited the paused run's status, so it drew that run's
    spinner and Pause/Stop buttons and read as a request already underway."""

    ws = workspace_with_data
    owner = assistant_chats.create_chat(ws)
    chat = assistant_chats.create_chat(ws)
    run = store.new_command_run(ws, "auto", {"source": "chat", "text": "full audit", "chat_id": owner["id"]})
    run["status"] = "paused"
    run["pending_commands"] = [{"id": "cmd_1", "text": "Draft the findings."}]
    store.save_run(ws, run)
    _queued_message(ws, chat["id"], run["id"], "cmd_1")

    card = _queued_card(ws, chat["id"])
    assert card["status"] == "queued"
    assert card["queued_command"] == {
        "command_id": "cmd_1", "state": "queued", "position": 2,
        "waiting_on_run_id": run["id"], "waiting_on_status": "paused",
        "resend_text": "Draft the findings.",
    }
    assert "paused" in card["current_activity"]
    assert "resume it" in card["current_activity"]


def test_a_request_that_did_not_run_carries_its_words_to_send_again(workspace_with_data):
    ws = workspace_with_data
    owner = assistant_chats.create_chat(ws)
    chat = assistant_chats.create_chat(ws)
    run = store.new_command_run(ws, "auto", {"source": "chat", "text": "full audit", "chat_id": owner["id"]})
    run["status"] = "cancelled"
    run["unrun_commands"] = [{"id": "cmd_1", "status": "not_run", "text": "Draft the findings."}]
    store.save_run(ws, run)
    _queued_message(ws, chat["id"], run["id"], "cmd_1")

    card = _queued_card(ws, chat["id"])
    assert card["status_label"] == "Didn't run"
    assert card["queued_command"]["state"] == "not_run"
    assert card["queued_command"]["resend_text"] == "Draft the findings."


def test_a_request_queued_behind_a_paused_run_tells_the_coordinator_it_has_not_started(
    workspace_with_data,
):
    ws = workspace_with_data
    run = store.new_command_run(ws, "auto", {"source": "chat", "text": "full audit"})
    run["status"] = "paused"
    store.save_run(ws, run)

    outcome = assistant_chats._queued_outcome(
        ws, run["id"], {"command": {"id": "cmd_1"}, "position": 2}, {"id": "msg_1"}
    )

    assert outcome["kind"] == "command_queued"
    assert outcome["waiting_on_status"] == "paused"
    assert outcome["position"] == 2
    assert outcome["note"].startswith("Not started.")
    assert "paused" in outcome["note"]


def test_status_labels_cover_every_status_the_store_can_produce():
    known = set(store.TERMINAL_STATUSES) | set(store.ACTIVE_STATUSES) | set(store.RESUMABLE_STATUSES)
    assert known <= set(assistant_chats._STATUS_LABELS)


# --------------------------------------------------------------------------- #
# Stage lines
# --------------------------------------------------------------------------- #
def test_stage_lines_report_counts_and_who_is_waiting():
    stage = _stage("review_required", [
        _unit(),
        _unit("awaiting_confirmation", "document_has_no_extractable_text", unit_id="u2"),
    ])
    assert narration.stage_started(stage) == "Document analysis — 2 items to work through."
    settled = narration.stage_settled(stage)
    assert "1 of 2 done" in settled
    assert "1 waiting on you" in settled
    assert "12s" in settled


def test_a_stage_that_never_ran_does_not_read_as_done():
    """A blocked stage has no units, and counting them alone said "done".

    A treasury run narrated its blocked approval stage as "Cycle rules made
    effective done" while the rules it would have approved did not exist — the
    stage never started, so there was nothing to count and nothing to contradict
    the word. The readiness that stopped it is the only account of why, and on a
    stage that never began it is still current.
    """

    stage = _stage("blocked", [], title="Cycle rules made effective")
    stage["started_at"] = None
    stage["readiness_before"] = {
        "state": "missing",
        "reasons": ["no cycle ruleset has been proposed to approve"],
    }

    settled = narration.stage_settled(stage)
    assert settled == (
        "Cycle rules made effective could not start · "
        "no cycle ruleset has been proposed to approve"
    )
    assert "done" not in settled


def test_a_failed_stage_does_not_claim_to_be_done():
    """It used to read "done · 1 failed", which says both at once."""

    stage = _stage("failed", [_unit("failed")], title="Cycle rules proposed for review")

    settled = narration.stage_settled(stage)
    assert settled == "Cycle rules proposed for review failed · 12s"


def test_a_succeeded_stage_still_reads_as_a_tally():
    """The common case is unchanged: an outcome word would only add noise."""

    stage = _stage("succeeded", [_unit(), _unit(unit_id="u2")])

    assert narration.stage_settled(stage) == "Document analysis — 2 of 2 done · 12s"


def test_partial_work_survives_a_failed_stage():
    """"3 of 5 done" reads very differently from a bare failure."""

    stage = _stage("failed", [
        _unit(), _unit(unit_id="u2"), _unit(unit_id="u3"),
        _unit("failed", unit_id="u4"), _unit("failed", unit_id="u5"),
    ])

    settled = narration.stage_settled(stage)
    assert settled == "Document analysis failed · 3 of 5 done · 2 failed · 12s"


# --------------------------------------------------------------------------- #
# Next steps
# --------------------------------------------------------------------------- #
def test_next_steps_come_from_readiness_and_preserve_declared_outcomes():
    from app.agent import routing

    state = {
        "documents.analysis_generated": {"state": "missing", "reasons": ["1 document(s) have no generated analysis"]},
        "planning.apm_ready": {"state": "satisfied"},
        "planning.rcm_ready": {"state": "missing", "reasons": []},
        "report.working_draft": {"state": "blocked"},
    }
    steps = narration.next_steps(None, state)
    assert [item["capability"] for item in steps] == [
        "documents.analysis_generated",
        "planning.rcm_ready",
    ]
    assert steps[0]["reason"] == "1 document(s) have no generated analysis"
    # The clicked suggestion carries its declared outcome. Routing must honor
    # that structured value rather than attempting to infer it from display
    # wording, which can legitimately vary over time.
    all_missing = {key: {"state": "missing"} for key in narration._NEXT_STEPS}
    all_steps = narration.next_steps(None, all_missing, limit=len(narration._NEXT_STEPS))
    assert len(all_steps) == len(narration._NEXT_STEPS)
    for step in all_steps:
        if step["capability"] == "documents.analysis_generated":
            # Both branches of the documents graph, or evidence is left untyped.
            assert step["requested_outcomes"] == [
                "documents.outline_ready",
                "documents.categorized",
                "documents.segmented",
                "documents.types_classified",
                "documents.schemas_stamped",
                "documents.analysis_generated",
            ]
        else:
            assert step["requested_outcomes"] == [step["capability"]]
        resolved = routing.classify_command(
            {
                "source": "tab_button",
                "text": step["command"],
                "requested_outcomes": step["requested_outcomes"],
            }
        )
        assert resolved["decided_by"] == "explicit_outcomes"
        assert resolved["requested_outcomes"] == step["requested_outcomes"]


def test_next_steps_never_break_a_chat_load():
    class Exploding:
        pass

    assert narration.next_steps(Exploding(), None) == []


def test_next_steps_offer_document_tests_when_definitions_block_execution():
    state = {
        "doc_tests.definitions_ready": {"state": "review_required"},
        "doc_tests.executed": {
            "state": "blocked",
            "pending": 9,
            "blocking_on": ["doc_tests.definitions_ready"],
            "reasons": ["9 Document Test(s) have unchecked items"],
        },
    }

    assert narration.next_steps(None, state) == [{
        "capability": "doc_tests.executed",
        "requested_outcomes": ["doc_tests.executed"],
        "label": "Run document tests",
        "command": "Run the outstanding Document Tests.",
        "reason": "9 Document Test(s) have unchecked items",
    }]


def test_next_steps_offer_findings_when_result_rollup_is_the_only_prerequisite():
    state = {
        "results.rolled_up": {"state": "missing"},
        "findings.drafted": {
            "state": "blocked",
            "eligible": 2,
            "blocking_on": ["results.rolled_up"],
            "reasons": ["2 eligible observation(s) need finding drafts"],
        },
    }

    assert narration.next_steps(None, state) == [{
        "capability": "findings.drafted",
        "requested_outcomes": ["findings.drafted"],
        "label": "Draft findings",
        "command": "Draft findings.",
        "reason": "2 eligible observation(s) need finding drafts",
    }]


def test_guided_workflows_hide_completed_areas():
    state = {
        "planning.apm_ready": {"state": "satisfied"},
        "planning.rcm_ready": {"state": "satisfied"},
        "tests.specified": {"state": "satisfied"},
        "doc_tests.executed": {"state": "missing"},
        "analysis.executed": {"state": "missing"},
        "findings.drafted": {"state": "missing"},
        "working_papers.generated": {"state": "missing"},
        "report.working_draft": {"state": "missing"},
        "audit.verified": {"state": "missing"},
    }

    commands = [item["command"] for item in narration.guided_workflows(state)]

    assert "plan" not in commands
    assert {"full_audit", "analyze_data", "run_document_tests", "generate_report"} <= set(commands)


def test_plan_sentence_reads_as_prose():
    text = narration.plan_sentence(
        ["Document analysis", "Planning context", "Audit planning memorandum"],
        ["Document text"],
        added_prerequisites=True,
    )
    assert text.startswith("I'll work through document analysis, planning context, then audit planning memorandum.")
    assert "Document text is already done" in text
    assert not re.search(r"[a-z_]+\.[a-z_]+", text)


def test_plan_sentence_says_why_settled_work_is_being_redrafted():
    """Rework the auditor did not ask for has to explain itself.

    "I'll do the risk and control matrix" is true and useless next to an
    artifact that already exists: the reader edited the memorandum an hour ago
    and is owed the connection.
    """

    text = narration.plan_sentence(
        ["Cycle design", "Risk and control matrix"],
        ["Audit planning memorandum"],
        stale_titles=["Risk and control matrix"],
        stale_parents=["planning:apm"],
    )

    assert (
        "Risk and control matrix was drafted against an earlier audit planning "
        "memorandum, so I'll redraft it." in text
    )
    assert "Audit planning memorandum is already done" in text
    assert not re.search(r"[a-z_]+\.[a-z_]+", text)


def test_plan_sentence_names_an_unlabelled_parent_without_leaking_its_ref():
    text = narration.plan_sentence(
        ["Executable test specifications"],
        [],
        stale_titles=["Executable test specifications"],
        stale_parents=["rcm:RCM-01"],
    )

    assert "so I'll redraft it." in text
    assert "rcm:RCM-01" not in text


# --------------------------------------------------------------------------- #
# Context notes: which sources a step read, and which it declined
# --------------------------------------------------------------------------- #
class _Selection:
    def __init__(self, source_id, source_ref=""):
        self.source_id = source_id
        self.source_ref = source_ref


class _Omission:
    def __init__(self, source_id, reason, source_ref=None):
        self.source_id = source_id
        self.reason = reason
        self.source_ref = source_ref


class _Manifest:
    def __init__(self, selections=(), omissions=()):
        self.selections = list(selections)
        self.omissions = list(omissions)


class _Workspace:
    def __init__(self, documents=()):
        self.documents = list(documents)


def _documents():
    return [
        {"id": "d1", "title": "procurement_sop_extracts", "category": "policy",
         "source": "Procurement SOP Extracts.docx"},
        {"id": "d2", "title": "financial_approval_matrix", "category": "policy",
         "source": "Financial Approval Matrix.docx"},
        {"id": "d3", "title": "minutes_of_meeting_cfo", "category": "minutes",
         "source": "Minutes of Meeting - CFO.docx"},
        {"id": "v1", "title": "po2024004_purchase_order", "category": "evidence",
         "source": "PO2024004_Purchase_Order.pdf"},
        {"id": "v2", "title": "grn2024004_signed_receipt", "category": "evidence",
         "source": "GRN2024004_Signed_Receipt.pdf"},
    ]


def test_context_note_names_documents_by_the_file_the_auditor_recognises():
    manifest = _Manifest(selections=[
        _Selection("planning_context", "planning:context"),
        _Selection("planning_documents", "document:d1"),
        _Selection("planning_documents", "document:d3"),
    ])

    text = narration.context_note(
        manifest, _Workspace(_documents()), label="Audit planning memorandum"
    )

    # The file as it arrived, not the slug derived from it.
    assert "Procurement SOP Extracts.docx" in text
    assert "Minutes of Meeting - CFO.docx" in text
    assert "procurement_sop_extracts" not in text
    # Documents lead their own sentence; supporting material follows.
    assert text.startswith("Reading 2 documents for Audit planning memorandum:")
    assert "Also the planning context." in text


def test_context_note_reports_a_selector_decision_as_scope_not_failure():
    manifest = _Manifest(
        selections=[_Selection("planning_documents", "document:d1")],
        omissions=[
            _Omission("planning_documents", "Local selector strategy 'lexical' did not match the candidate.", "document:v1"),
            _Omission("planning_documents", "Local selector strategy 'lexical' did not match the candidate.", "document:v2"),
        ],
    )

    text = narration.context_note(manifest, _Workspace(_documents()))

    # Declined material is named by kind, which is what carries the decision.
    assert "Holding back 2 transaction documents — outside this step's scope." in text
    assert "did not match" not in text
    assert "selector" not in text


def test_context_note_reports_a_source_once_when_two_reasons_apply():
    manifest = _Manifest(
        selections=[_Selection("planning_context", "planning:context")],
        omissions=[
            _Omission("population_summary", "Global or per-source size limit reached.", "table:x"),
            _Omission("population_summary", "Optional context source supplied no permitted items."),
        ],
    )

    text = narration.context_note(manifest, _Workspace())

    assert text.count("population summary") == 1
    assert "past the size limit" in text
    assert "not available" not in text


def test_context_note_counts_one_document_when_pages_are_selected_separately():
    manifest = _Manifest(selections=[
        _Selection("document_pages", "document:d1:page:00001"),
        _Selection("document_pages", "document:d1:page:00002"),
    ])

    text = narration.context_note(manifest, _Workspace(_documents()))

    assert text.startswith("Reading 1 document:")
    assert "Procurement SOP Extracts.docx" in text


def test_context_note_groups_documents_by_category_beyond_the_naming_limit():
    documents = [
        {"id": f"v{index}", "title": f"voucher_{index}", "category": "evidence",
         "source": f"VOUCHER-{index}.pdf"}
        for index in range(10)
    ]
    manifest = _Manifest(selections=[
        _Selection("documents", f"document:v{index}") for index in range(10)
    ])

    text = narration.context_note(manifest, _Workspace(documents))

    assert "10 transaction documents" in text
    assert "VOUCHER-0.pdf" not in text


def test_context_note_names_regulations_as_regulations():
    documents = [
        {"id": f"r{index}", "title": f"regulation_{index}", "category": "regulation",
         "source": f"CIRCULAR-{index}.pdf"}
        for index in range(10)
    ]
    manifest = _Manifest(selections=[
        _Selection("documents", f"document:r{index}") for index in range(10)
    ])

    text = narration.context_note(manifest, _Workspace(documents))

    assert "10 regulations" in text


def test_context_note_does_not_double_pluralise_an_already_plural_source_id():
    manifest = _Manifest(selections=[
        _Selection("analysis_results", "analysis:a1"),
        _Selection("analysis_results", "analysis:a2"),
    ])

    text = narration.context_note(manifest, _Workspace())

    assert "2 analysis results" in text
    assert "resultss" not in text


def test_context_note_gives_a_lone_unlabelled_source_an_article():
    manifest = _Manifest(selections=[_Selection("observation", "observation:o1")])

    text = narration.context_note(manifest, _Workspace())

    assert text.startswith("Reading the observation")


# --------------------------------------------------------------------------- #
# Milestone text: briefings, not machine descriptions
# --------------------------------------------------------------------------- #
def test_clip_trims_on_a_word_boundary():
    text = "Governance metadata is not stated in the supplied document: owner and version"

    assert narration.clip(text, 40) == "Governance metadata is not stated in…"
    assert narration.clip(text, len(text)) == text
    assert narration.clip("", 10) == ""


def test_clip_falls_back_to_a_hard_cut_without_a_word_boundary():
    assert narration.clip("x" * 40, 10) == "xxxxxxxxx…"


def test_milestone_highlights_are_clipped_without_cutting_a_word():
    run: dict = {"milestones": []}
    entry = narration.milestone(
        run,
        lambda *args: None,
        capability="planning.apm_ready",
        stage_id="apm",
        status="completed",
        headline="Audit planning memorandum ready",
        summary="Planning rests on 2 policy documents and 2 sets of minutes.",
        highlights=[{
            "severity": "warning",
            "label": "Governance metadata is not stated in the supplied document: " + "detail " * 40,
            "detail": "This matters for determining authorization and currency.",
            "artifact_ref": "document:d1",
        }],
    )

    assert entry is not None
    label = entry["highlights"][0]["label"]
    assert len(label) <= 160
    assert label.endswith("…")
    # A clipped label never ends mid-word.
    assert not label[:-1].endswith(" ")
    assert "detail detail" in label


def test_milestone_keeps_at_most_three_highlights():
    run: dict = {"milestones": []}
    entry = narration.milestone(
        run,
        lambda *args: None,
        capability="planning.rcm_ready",
        stage_id="rcm",
        status="completed",
        headline="Risk and control matrix ready",
        summary="27 rows.",
        highlights=[
            {"severity": "warning", "label": f"Risk {index}", "detail": ""}
            for index in range(6)
        ],
    )

    assert entry is not None
    assert [item["label"] for item in entry["highlights"]] == ["Risk 0", "Risk 1", "Risk 2"]


# --------------------------------------------------------------------------- #
# Where the run's cards sort, and how many of them there are
# --------------------------------------------------------------------------- #
def test_run_card_sorts_after_the_context_it_read():
    """A receipt belongs below everything the run has said, cards included."""
    run = {
        "created": "2026-08-14T06:00:00+00:00",
        "messages": [{"role": "agent", "content": "Working.", "at": "2026-08-14T06:00:05+00:00"}],
        "context_reads": [
            {"at": "2026-08-14T06:00:10+00:00", "stage_title": "One"},
            {"at": "2026-08-14T06:00:40+00:00", "stage_title": "Two"},
        ],
    }

    anchor = assistant_chats._run_card_anchor(run, run["created"])

    assert anchor == "2026-08-14T06:00:40+00:00"


def test_context_reads_of_one_stage_become_one_card():
    """A fan-out reads a document per unit; the auditor read them as a stage."""
    reads = [
        {
            "at": "2026-08-14T06:00:10+00:00",
            "stage_title": "Document chunk analysis",
            "documents": [{"document_id": "d1", "name": "A.pdf"}],
            "withheld": [],
            "supporting": ["the planning context"],
            "unavailable": [],
            "sentence": "Reading 1 document.",
        },
        {
            "at": "2026-08-14T06:00:20+00:00",
            "stage_title": "Document chunk analysis",
            "documents": [{"document_id": "d2", "name": "B.docx"}],
            "withheld": [],
            "supporting": ["the planning context"],
            "unavailable": ["the methodology pack"],
            "sentence": "Reading 1 document.",
        },
        {
            "at": "2026-08-14T06:01:00+00:00",
            "stage_title": "Audit planning memorandum",
            "documents": [{"document_id": "d1", "name": "A.pdf"}],
            "withheld": [{"document_id": "v1", "name": "V.pdf"}],
            "supporting": [],
            "unavailable": [],
            "sentence": "Reading 1 document for Audit planning memorandum.",
        },
    ]

    groups = assistant_chats._coalesced_context_reads(reads)

    assert len(groups) == 2
    assert [item["document_id"] for item in groups[0]["documents"]] == ["d1", "d2"]
    # Anchored where the stage's reading began.
    assert groups[0]["at"] == "2026-08-14T06:00:10+00:00"
    # Supporting material is a set across the stage, not a repeated list.
    assert groups[0]["supporting"] == ["the planning context"]
    assert groups[0]["unavailable"] == ["the methodology pack"]
    # One unit's sentence must not be presented as the whole stage's.
    assert groups[0]["sentence"] == ""
    # A stage read once keeps its own sentence and its own documents.
    assert groups[1]["sentence"] == "Reading 1 document for Audit planning memorandum."
    assert [item["document_id"] for item in groups[1]["withheld"]] == ["v1"]
    assert "merged" not in groups[0]


def test_a_document_read_twice_in_one_stage_is_listed_once():
    reads = [
        {
            "at": "2026-08-14T06:00:10+00:00", "stage_title": "Chunks",
            "documents": [{"document_id": "d1", "name": "A.pdf"}],
            "withheld": [], "supporting": [], "unavailable": [], "sentence": "",
        },
        {
            "at": "2026-08-14T06:00:20+00:00", "stage_title": "Chunks",
            "documents": [{"document_id": "d1", "name": "A.pdf"}],
            "withheld": [], "supporting": [], "unavailable": [], "sentence": "",
        },
    ]

    groups = assistant_chats._coalesced_context_reads(reads)

    assert len(groups) == 1
    assert len(groups[0]["documents"]) == 1


def test_context_read_promotes_the_work_product_a_stage_rests_on():
    """For the RCM the memorandum is the main context, not footer plumbing."""
    manifest = _Manifest(selections=[
        _Selection("current_apm", "planning:apm"),
        _Selection("rcm_template", "template:rcm"),
        _Selection("documents", "document:d1"),
    ])

    read = narration.context_read(
        manifest, _Workspace(_documents()), label="Risk and control matrix"
    )

    assert [item["name"] for item in read["artifacts"]] == ["Audit planning memorandum"]
    assert read["artifacts"][0]["destination"] == "apm"
    # Promoted out of the footer, not duplicated into both.
    assert "the current APM" not in read["supporting"]
    assert "the RCM template" in read["supporting"]


def test_a_stage_does_not_card_the_artifact_it_is_writing():
    """"Reading … Audit planning memorandum" under that same heading is noise."""
    manifest = _Manifest(selections=[
        _Selection("current_apm", "planning:apm"),
        _Selection("documents", "document:d1"),
    ])

    read = narration.context_read(
        manifest, _Workspace(_documents()), label="Audit planning memorandum"
    )

    assert read["artifacts"] == []
    # Still reported, just where a revision target belongs.
    assert "the current APM" in read["supporting"]


def test_row_level_artifacts_never_become_cards():
    """A stage walking 27 RCM rows must not show 27 work products."""
    manifest = _Manifest(selections=[
        _Selection("rcm_row", f"rcm:RCM-{index:04X}") for index in range(27)
    ] + [_Selection("documents", "document:d1")])

    read = narration.context_read(
        manifest, _Workspace(_documents()), label="Planned tests"
    )

    assert read["artifacts"] == []


# --------------------------------------------------------------------------- #
# The narration diet (step 1): said once, not once per unit
# --------------------------------------------------------------------------- #
def _runner_on_a_stage(workspace_with_data, *, total=7):
    """A runner whose live activity is one workflow stage of ``total`` units."""
    run = store.new_run(workspace_with_data, "auto")
    handle = runner.RunHandle(workspace_with_data.id, run["id"])
    active = base.BaseRunner(workspace_with_data, run, handle)
    active.set_activity(
        "workflow.test_generation",
        "RCM tests",
        current=0,
        total=total,
        task_id="workflow:test_generation",
    )
    return active


def test_a_slow_call_never_speaks_in_the_transcript(workspace_with_data):
    """Run ``67df8c`` opened by saying the same sentence five times.

    Capping it at once per stage still left a present-tense "Still … — this is
    taking longer than usual." in every finished transcript; a wait is news only
    while it lasts.
    """
    active = _runner_on_a_stage(workspace_with_data)

    for _ in range(5):
        active._emit_model_wait_heartbeat("agent:test_generate")
    active.set_activity(
        "workflow.findings", "Findings", current=0, total=3, task_id="workflow:findings"
    )
    active._emit_model_wait_heartbeat("agent:finding")

    assert active.run.get("messages") in (None, [])


def test_a_wait_moves_the_live_strip_instead(workspace_with_data):
    """"Still going" belongs somewhere that replaces itself, not somewhere that accumulates."""
    active = _runner_on_a_stage(workspace_with_data)
    active._emit_model_wait_heartbeat("agent:test_generate")
    assert active.run["activity"]["detail"] == "running long (unit 1 of 7)"

    active.set_activity(
        "workflow.test_generation",
        "RCM tests",
        current=2,
        total=7,
        task_id="workflow:test_generation",
    )
    active._emit_model_wait_heartbeat("agent:test_generate")

    assert active.run["activity"]["detail"] == "running long (unit 3 of 7)"


def _repair_narrator(workspace_with_data):
    from app.agent.runtime.workflow_runner import WorkflowRunner
    from app.agent.runtime.workflow_runner import CapabilityExecutionRegistry

    run = store.new_run(workspace_with_data, "auto")
    handle = runner.RunHandle(workspace_with_data.id, run["id"])
    active = base.BaseRunner(workspace_with_data, run, handle)
    registry = workflow.CapabilityRegistry()
    return WorkflowRunner(
        subject=workspace_with_data,
        run=run,
        runtime=active.runtime,
        registry=registry,
        executions=CapabilityExecutionRegistry(),
    )


def test_a_repair_is_a_note_about_a_unit_not_a_message_to_the_auditor(
    workspace_with_data,
):
    """26 units in the evidence exhausted their repairs; each said so per attempt."""
    engine = _repair_narrator(workspace_with_data)
    stage = {"id": "test_generation", "capability": "tests.specified"}
    unit = {"id": "test:r-4", "title": "Generate tests — Unapproved payments"}

    engine._narrate_repair(stage, unit)(1, ("a", "b", "c"))

    assert engine.run["messages"] == []
    entry = engine.run["narration"][-1]
    assert entry["kind"] == "repair"
    assert entry["unit_id"] == "test:r-4"
    assert entry["stage_id"] == "test_generation"
    # Named by what it is about, so a rail of them says which rows struggled.
    assert entry["text"] == (
        "Unapproved payments: The first draft failed 3 checks; redoing it."
    )


def test_a_units_second_repair_is_silent(workspace_with_data):
    engine = _repair_narrator(workspace_with_data)
    stage = {"id": "test_generation", "capability": "tests.specified"}
    unit = {"id": "test:r-4", "title": "Generate tests — Unapproved payments"}
    repaired = engine._narrate_repair(stage, unit)

    repaired(1, ("a",))
    repaired(2, ("a", "b"))

    assert len(engine.run["narration"]) == 1


def _explain(requested, reused, stage_titles):
    registry = workflow.CapabilityRegistry()
    return routing._explanation(
        registry,
        list(requested) + list(reused),
        [{"capability": f"cap.{index}", "title": title} for index, title in enumerate(stage_titles)],
        list(reused),
        list(requested),
    )


def test_the_plan_line_does_not_list_the_closure_it_will_not_run():
    """Every treasuryfull run opened by naming twelve capabilities it skipped."""
    sentence = _explain(
        requested=["tests.specified"],
        reused=["planning.apm_ready", "planning.rcm_ready"],
        stage_titles=["RCM tests"],
    )

    assert sentence == "I'll work through rcm tests."
    assert "already done" not in sentence


def test_the_plan_line_says_so_when_the_request_itself_was_already_done():
    """Here the reuse is the answer: otherwise the run reads as having done nothing."""
    sentence = _explain(
        requested=["planning.apm_ready"],
        reused=["planning.apm_ready"],
        stage_titles=[],
    )

    assert "already done" in sentence


def test_an_optional_source_nobody_supplied_is_not_reported_as_unavailable():
    """"Your instruction was not available." on a run given no instruction.

    ``instruction`` is optional on five presets, so it is absent on nearly every
    run — as is ``current_tests`` on a first draft. Reporting that as a source
    the step could not find described a shortfall where there was none. A
    *required* source that is unavailable never reaches the narration at all:
    the resolver raises rather than omitting it.
    """
    manifest = _Manifest(
        selections=[_Selection("rcm_row", "rcm:R-1")],
        omissions=[
            _Omission("instruction", "Optional context source is unavailable."),
        ],
    )

    text = narration.context_note(manifest, _Workspace())

    assert "not available" not in text
    assert "instruction" not in text
    assert text == "Reading the target RCM row."


def test_a_source_excluded_by_permission_is_still_reported_as_unavailable():
    """The mute above is for absence by design, not for material held back."""
    manifest = _Manifest(
        selections=[_Selection("rcm_row", "rcm:R-1")],
        omissions=[
            _Omission("exception_rows", "Optional context source supplied no permitted items."),
        ],
    )

    text = narration.context_note(manifest, _Workspace())

    assert "The exception rows was not available." in text


def test_the_context_card_lists_the_sources_that_were_not_available():
    """``unavailable`` was compared against a kind name that does not exist."""
    manifest = _Manifest(
        selections=[
            _Selection("planning_documents", "document:d1"),
            _Selection("rcm_row", "rcm:R-1"),
        ],
        omissions=[
            _Omission("exception_rows", "Optional context source supplied no permitted items."),
            _Omission("instruction", "Optional context source is unavailable."),
        ],
    )

    card = narration.context_read(manifest, _Workspace(_documents()))

    assert card["unavailable"] == ["the exception rows"]


def test_tests_waiting_on_evidence_are_one_calm_line_not_eight_alarms():
    """The Treasury run's run cards carried eight orange "… stopped: No
    treasury_deal_ticket record states 'x'" boxes, one per evidence-gap test,
    on every run that touched fieldwork. They are one fact — evidence that was
    never supplied — and not a decision the run is waiting for.
    """
    from app.agent.executors.fieldwork import EVIDENCE_AWAITED

    titles = [
        "Run document test — ALCO reporting of out-of-hours deals",
        "Run document test — Amendment review",
        "Run document test — Settlement count",
    ]
    stage = _stage(
        "review_required",
        [
            _unit("blocked", EVIDENCE_AWAITED, title=title, unit_id=f"u{index}")
            for index, title in enumerate(titles)
        ],
        title="Fieldwork execution",
        stage_id="fieldwork_execution",
    )
    run = _run(stages=[stage])

    items = narration.blockers(run)
    assert len(items) == 1
    item = items[0]
    assert item["severity"] == "evidence"
    assert item["where"] == "doc-tests"
    assert "stopped" not in item["message"]
    assert item["message"].startswith("3 tests are waiting for evidence")
    assert "Amendment review" in item["message"]

    closing = narration.closing_text(run)
    assert "need a decision" not in closing
    assert "3 tests are waiting for evidence" in closing


def test_an_evidence_wait_does_not_hide_a_real_decision():
    from app.agent.executors.fieldwork import EVIDENCE_AWAITED

    stage = _stage(
        "review_required",
        [
            _unit("blocked", EVIDENCE_AWAITED, title="Run document test — Settlement count", unit_id="u1"),
            _unit("blocked", "ambiguous_relationship_requires_confirmation", title="Join — deals", unit_id="u2"),
        ],
    )
    closing = narration.closing_text(_run(stages=[stage]))

    assert "1 thing needs a decision from you" in closing
    assert "1 test is waiting for evidence" in closing


def test_a_run_waiting_only_on_evidence_does_not_read_needs_you():
    from app import assistant_chats
    from app.agent.executors.fieldwork import EVIDENCE_AWAITED

    stage = _stage(
        "review_required",
        [_unit("blocked", EVIDENCE_AWAITED, title="Run document test — Settlement count")],
    )
    projection = assistant_chats._run_projection(_run(stages=[stage], id="run-1"))

    assert projection["pending_attention"] is False
    assert projection["blockers"][0]["severity"] == "evidence"


def test_a_run_recorded_before_the_code_still_reads_as_awaiting_evidence():
    """Runs already on disk carry each test's own sentence as the unit error."""

    units = [
        dict(_unit("blocked", "No treasury_deal_ticket record states 'alco_reporting'",
                   title="Run document test — ALCO reporting", unit_id="u1"), kind="document_test_execution"),
        dict(_unit("blocked", "No fx_contract record states 'settlement_count'",
                   title="Run document test — Settlement count", unit_id="u2"), kind="document_test_execution"),
    ]
    items = narration.blockers(_run(stages=[_stage("review_required", units)]))

    assert len(items) == 1
    assert items[0]["severity"] == "evidence"
    assert items[0]["message"].startswith("2 tests are waiting for evidence")


# --------------------------------------------------------------------------- #
# Where the auditor's instruction went. A run that was given one says which
# steps read it, or that none did and why, so an instruction never vanishes
# behind a "Done".
# --------------------------------------------------------------------------- #
def _instructed(*, instruction="Focus on settlement.", consumers=(), stages=()):
    return {
        "id": "20261107-000000-bbbbbb",
        "workflow": {"scope": {"instruction": instruction} if instruction else {},
                     "stages": list(stages)},
        "instruction_consumers": list(consumers),
    }


def _ran(capability, title, units=1):
    return {"capability": capability, "title": title,
            "units": [{"id": f"u{index}"} for index in range(units)]}


def test_the_close_names_the_steps_an_instruction_was_given_to():
    run = _instructed(
        consumers=["analysis.register_ready", "analysis.summarized"],
        stages=[_ran("analysis.register_ready", "Assertion register"),
                _ran("analysis.summarized", "Analysis summary")],
    )

    assert narration.instruction_account(run) == (
        "Your instructions were given to: Assertion register and Analysis summary."
    )


def test_an_instruction_that_met_only_current_outcomes_says_so():
    """Nothing ran because everything was in place: say the instruction was not
    applied, rather than report success."""

    run = _instructed(stages=[_ran("planning.apm_ready", "Planning memorandum", units=0)])

    account = narration.instruction_account(run)
    assert account.startswith("Your instructions reached no step")
    assert "already in place" in account
    assert account in narration.closing_text({**run, "status": "completed"}, "completed")


def test_an_instruction_no_running_step_takes_names_the_steps_that_ran():
    run = _instructed(stages=[_ran("data.relationships_inferred", "Table relationships")])

    assert narration.instruction_account(run) == (
        "Your instructions reached no step: none of the steps that ran "
        "(Table relationships) takes instructions."
    )


def test_a_run_without_an_instruction_says_nothing_about_one():
    assert narration.instruction_account(_instructed(instruction="")) == ""


def test_chunk_omissions_report_sections_of_document_not_omitted_document():
    from types import SimpleNamespace

    ws = SimpleNamespace(
        documents=[
            {
                "id": "doc_1",
                "source": "C6-Annex-II.txt",
                "title": "c6_annex_ii",
                "category": "policy",
            }
        ]
    )
    omissions = [
        SimpleNamespace(
            source_id="chunk_analyses",
            source_ref=f"document:doc_1:chunk:AC-{idx:04d}",
            reason="Ordered source budget reached.",
        )
        for idx in range(11, 25)
    ]
    clauses = narration._omission_clauses(omissions, ws)
    assert clauses == [
        "Leaving out 14 sections of C6-Annex-II.txt — past the size limit."
    ]

    blocker = narration._blocker(
        {"id": "document_analysis", "title": "Document analysis"},
        {
            "id": "document_analysis:doc_1",
            "kind": "document_analysis_reduction",
            "title": "Consolidate analysis — C6-Annex-II.txt",
            "status": "awaiting_confirmation",
            "error": "analysis_coverage_is_partial",
        },
    )
    assert "page limit" not in blocker["message"].casefold()
    assert "left out" in blocker["message"].casefold()
