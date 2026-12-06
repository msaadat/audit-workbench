"""Framework slice S4: an ``over_notes`` skill reduces a document's section notes.

The document pipeline's map step writes one typed note per section — its
requirements, roles, terms and the rest, each citing the passages it was read
from. A document skill is a reduction over those notes: it names the fields it
reads, is run once per document, is given only those fields, and cites the
notes' own citations, which the filed output resolves back to a page and a
passage. It never reads the pages, and never pays to map them again.
"""

from __future__ import annotations

import hashlib

import pytest

from app import document_analysis, documents, skills
from app.agent.context.skill_coverage import notes_coverage, supplied_section
from conftest import FakeAgentLLM, wait_run
from app.agent import runner


CHECKLIST_MD = """---
name: notes-checklist
description: A checklist of what a policy requires, from its section notes.
mode: over_notes
output_kind: checklist
note_fields: [requirements]
inputs:
  - name: policy
    kind: document
    max: 3
---
Write one checklist item per requirement: what should be true, and the
citation it stands on.
"""

CHECKLIST_SCHEMA = {
    "type": "object",
    "required": ["items"],
    "additionalProperties": False,
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["item", "citation"],
                "properties": {"item": {"type": "string"}, "citation": {"type": "string"}},
            },
        }
    },
}

PAGE_ONLY = "This sentence is on the page and in no note."


def _configured(monkeypatch, reply) -> FakeAgentLLM:
    from app import llm

    fake = FakeAgentLLM({"agent:skill_notes": reply})
    monkeypatch.setattr(llm, "chat", fake)
    monkeypatch.setattr(
        llm, "agent_status", lambda: {"configured": True, "backend": "fake", "model": "fake"}
    )
    return fake


def _calls(fake) -> list[str]:
    return [
        "\n".join(str(message.get("content") or "") for message in call["messages"][1:])
        for call in fake.calls
        if call["tag"] == "agent:skill_notes"
    ]


def _note(document: dict, number: int, *, action: str, page: int, purpose: str = "") -> dict:
    return {
        "unit_text_sha": hashlib.sha1(f"{document['id']}-{number}-{action}".encode()).hexdigest(),
        "source_sha1": document["sha1"],
        "pages": [page],
        "heading_path": [f"{number}. Section {number}"],
        "purpose": purpose or f"Section {number} purpose [c1].",
        "requirements": [
            {
                "actor": "Treasurer", "action": action, "timing_or_frequency": "",
                "threshold": "", "evidence_expected": "", "citation_ids": ["c1"],
            }
        ] if action else [],
        "citations": [{"id": "c1", "page": page, "excerpt": f"{action or purpose} (p.{page})"}],
    }


def _policy(ws, name: str, notes: list[tuple[str, int]]) -> str:
    document = documents.add_document(
        ws, name, f"Policy\n{PAGE_ONLY}\n".encode(), category="policy"
    )
    document = next(item for item in ws.reload().documents if item["id"] == document["id"])
    for number, (action, page) in enumerate(notes, start=1):
        document_analysis.save_section_note(
            ws, document["id"], _note(document, number, action=action, page=page)
        )
    return str(document["id"])


def _run(ws, inputs, *, force=False):
    started = runner.start_command_run(
        ws,
        "auto",
        {
            "source": "tab_button",
            "text": "Run notes-checklist.",
            "goal_template": "skill_run",
            "requested_outcomes": ["skills.ran"],
            "target_refs": ["skill:notes-checklist", *inputs],
            "generation_mode": "force" if force else "reuse_existing",
        },
    )
    return wait_run(ws, started["id"], timeout=90)


def _cite_first(user: str) -> dict:
    cited = "s1.c1" if "[s1.c1]" in user or '"s1.c1"' in user else "s2.c1"
    return {"items": [{"item": "Payments are approved", "citation": f"[{cited}]"}]}


# --------------------------------------------------------------------------- #
# The definition
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("front", "message"),
    [
        ("note_fields: []", "names the section-note fields it reads"),
        ("note_fields: [requirements, footnotes]", "footnotes, which section notes do not hold"),
    ],
)
def test_an_over_notes_skill_names_fields_the_notes_hold(workspace_with_data, front, message):
    text = CHECKLIST_MD.replace("note_fields: [requirements]", front)
    with pytest.raises(skills.SkillError, match=message):
        skills.save_skill(workspace_with_data, skill_md=text, schema=CHECKLIST_SCHEMA)


def test_an_over_notes_skill_reads_documents_and_nothing_else(workspace_with_data):
    text = CHECKLIST_MD.replace("kind: document", "kind: table")
    with pytest.raises(skills.SkillError, match="reads documents only"):
        skills.save_skill(workspace_with_data, skill_md=text, schema=CHECKLIST_SCHEMA)
    single = CHECKLIST_MD.replace("mode: over_notes", "mode: single")
    with pytest.raises(skills.SkillError, match="read only by an over_notes skill"):
        skills.save_skill(workspace_with_data, skill_md=single, schema=CHECKLIST_SCHEMA)


def test_the_fields_it_reads_are_part_of_what_it_is(workspace_with_data):
    saved = skills.save_skill(workspace_with_data, skill_md=CHECKLIST_MD, schema=CHECKLIST_SCHEMA)
    assert saved["mode"] == "over_notes"
    assert saved["note_fields"] == ["requirements"]
    wider = skills.save_skill(
        workspace_with_data,
        skill_md=CHECKLIST_MD.replace("[requirements]", "[requirements, roles]"),
        schema=CHECKLIST_SCHEMA,
    )
    assert wider["version"] != saved["version"]


# --------------------------------------------------------------------------- #
# A run
# --------------------------------------------------------------------------- #
def test_each_document_is_reduced_from_its_notes_and_filed_on_its_own(
    monkeypatch, workspace_with_data
):
    ws = workspace_with_data
    first = _policy(ws, "payments-policy.txt", [("Approve payments", 1), ("", 2)])
    second = _policy(ws, "treasury-policy.txt", [("Reconcile accounts monthly", 3)])
    skills.save_skill(ws, skill_md=CHECKLIST_MD, schema=CHECKLIST_SCHEMA)
    fake = _configured(monkeypatch, _cite_first)

    run = _run(ws, [f"document:{first}", f"document:{second}"])

    assert run["status"] == "completed", run.get("error")
    calls = _calls(fake)
    # One reduction per document, each over that document's notes alone.
    assert len(calls) == 2
    by_document = {
        ("Approve payments" in user): user for user in calls
    }
    payments, treasury = by_document[True], by_document[False]
    assert "Reconcile accounts" not in payments and "Reconcile accounts monthly" in treasury
    # Only the fields the skill names: no purpose, and no page text.
    assert "Section 1 purpose" not in payments
    assert PAGE_ONLY not in payments
    # The section with nothing in those fields is not offered.
    assert '"section":"s2"' not in payments
    # Citations are made unique by their section.
    assert "s1.c1" in payments

    ws = ws.reload()
    assert len(ws.files) == 2
    assert set(run["skill_run"]["file_ids"]) == {item["id"] for item in ws.files}
    filed = next(item for item in ws.files if item["input_refs"] == [f"document:{first}"])
    assert filed["title"] == "notes-checklist — payments policy"
    assert filed["complete"] is True
    (coverage,) = filed["coverage"]
    assert coverage["sections_held"] == coverage["sections_supplied"] == 1
    assert coverage["pages_held"] == 1 and coverage["pages_withheld"] == ""
    # What the answer cites resolves back to the page and the passage.
    assert filed["citations"] == {
        "s1.c1": {
            "document_id": first, "section": "1. Section 1", "page": 1,
            "excerpt": "Approve payments (p.1)",
        }
    }
    assert filed["provenance"]["produced_by"]["worker"] == "skills.over_notes"
    assert set(filed["provenance"]["derived_from"]) == {
        "skill:notes-checklist", f"document:{first}",
    }

    # Asked again, it is answered from disk.
    again = _run(ws, [f"document:{first}", f"document:{second}"])
    assert again["status"] == "completed"
    assert len(_calls(fake)) == 2

    # A document whose notes move is a new question for that document only.
    document = next(item for item in ws.documents if item["id"] == second)
    document_analysis.save_section_note(
        ws, second, _note(document, 2, action="Review limits yearly", page=4)
    )
    third = _run(ws, [f"document:{first}", f"document:{second}"])
    assert third["status"] == "completed", third.get("error")
    later = _calls(fake)[2:]
    assert len(later) == 1 and "Review limits yearly" in later[0]


def test_a_document_without_notes_asks_for_its_analysis(monkeypatch, workspace_with_data):
    ws = workspace_with_data
    document = documents.add_document(ws, "branch-policy.txt", b"Cash is counted daily.")
    skills.save_skill(ws, skill_md=CHECKLIST_MD, schema=CHECKLIST_SCHEMA)
    fake = _configured(monkeypatch, _cite_first)

    run = _run(ws.reload(), [f"document:{document['id']}"])

    assert run["status"] != "completed"
    assert "branch policy" in run["error"] and "analyse the document first" in run["error"]
    assert _calls(fake) == []


def test_a_citation_no_note_carries_is_repaired(monkeypatch, workspace_with_data):
    ws = workspace_with_data
    document_id = _policy(ws, "payments-policy.txt", [("Approve payments", 1)])
    skills.save_skill(ws, skill_md=CHECKLIST_MD, schema=CHECKLIST_SCHEMA)
    replies = iter([
        {"items": [{"item": "Payments are approved", "citation": "[s9.c1]"}]},
        {"items": [{"item": "Payments are approved", "citation": "[s1.c1]"}]},
    ])
    fake = _configured(monkeypatch, lambda _user: next(replies))

    run = _run(ws, [f"document:{document_id}"])

    assert run["status"] == "completed", run.get("error")
    calls = _calls(fake)
    assert len(calls) == 2
    assert "[s9.c1] is not a citation any supplied note carries" in calls[1]
    (filed,) = ws.reload().files
    assert list(filed["citations"]) == ["s1.c1"]


def test_notes_past_the_budget_are_withheld_and_said_to_be(monkeypatch, workspace_with_data):
    ws = workspace_with_data
    long_action = "Approve payments " + "with two signatures " * 400
    document_id = _policy(ws, "payments-policy.txt", [(f"{long_action} {n}", n) for n in range(1, 21)])
    skills.save_skill(ws, skill_md=CHECKLIST_MD, schema=CHECKLIST_SCHEMA)
    fake = _configured(monkeypatch, _cite_first)

    run = _run(ws, [f"document:{document_id}"])

    assert run["status"] == "completed", run.get("error")
    (user,) = _calls(fake)
    assert "were not supplied" in user
    (filed,) = ws.reload().files
    (coverage,) = filed["coverage"]
    assert filed["complete"] is False
    assert coverage["sections_held"] == 20
    assert 0 < coverage["sections_supplied"] < 20
    # Withheld in source order: the tail, never a hole in the middle.
    supplied = coverage["sections_supplied"]
    assert coverage["sections_withheld"].startswith(f"s{supplied + 1}")
    assert any("sections of" in warning for warning in run.get("warnings") or [])


def test_coverage_counts_only_pages_no_supplied_section_covers():
    document = {
        "id": "D1", "title": "Policy",
        "sections": [
            {"section": "s1", "pages": [1, 2]},
            {"section": "s2", "pages": [2, 3]},
            {"section": "s4", "pages": [5]},
        ],
    }
    coverage = notes_coverage(document, ["s1"])
    assert coverage["sections_withheld"] == "s2, s4"
    assert coverage["pages_held"] == 4 and coverage["pages_supplied"] == 2
    assert coverage["pages_withheld"] == "3, 5"
    assert supplied_section("document:D1:section:0004") == ("D1", "s4")
    assert supplied_section("document:D1:page:00004") is None
