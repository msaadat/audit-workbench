"""What prose calls a document, and what a register item keeps from the
analysis.

A finding names documents by name and never as a file. A file name read as
words loses its capitals ("cloud onboarding sop"), so a document that states
its own title on its first line is called by that title. A register item made
from a regulation keeps what the regulation says and leaves blank what it
does not: "Not stated" in the actor column and "Page 1" as the section were
both carried into findings as if the regulation said them.
"""

from __future__ import annotations

from app import documents, requirement_registers as registers, workspaces
from app.agent.context import adapters

SOP = (
    "Cloud Onboarding Standard Operating Procedure\n\n"
    "Step 1. The business owner raises a cloud request with the Vendor Management Office.\n"
)


def _extracted(ws, name: str, text: str) -> dict:
    document = documents.add_document(ws, name, text.encode(), category="policy")
    documents.extract_document(ws, document["id"])
    return next(item for item in ws.reload().documents if item["id"] == document["id"])


def test_a_document_stating_its_title_is_called_by_it():
    ws = workspaces.create_workspace("Names")
    sop = _extracted(ws, "cloud-onboarding-sop.txt", SOP)

    assert documents.reference_name(sop) == "cloud onboarding sop"
    assert documents.prose_name(ws, sop) == "Cloud Onboarding Standard Operating Procedure"


def test_a_first_line_that_is_not_its_title_is_not_taken_for_one():
    ws = workspaces.create_workspace("Names")
    headed = _extracted(ws, "cloud-onboarding-sop.txt", "Confidential\n\n" + SOP)
    sentence = _extracted(
        ws, "branch-cash-policy.txt", "Branch cash is counted daily by the branch manager.\n"
    )
    unrelated = _extracted(ws, "treasury-limits.txt", "Internal Use Only Draft Copy\n\nLimits.\n")

    assert documents.prose_name(ws, headed) == "cloud onboarding sop"
    assert documents.prose_name(ws, sentence) == "branch cash policy"
    assert documents.prose_name(ws, unrelated) == "treasury limits"


def test_a_register_item_leaves_blank_what_the_regulation_does_not_say():
    item = registers.item_from_extracted(
        {
            "action": "Review service levels at least quarterly.",
            "actor": "Not stated",
            "timing_or_frequency": "At least quarterly.",
            "threshold": "not specified.",
            "heading_path": ["Page 1"],
            "pages": [1],
        },
        "doc-1",
    )

    assert item["actor"] == ""
    assert item["threshold"] == ""
    assert item["timing"] == "At least quarterly."
    assert item["section"] == ""
    assert item["citation"] == "p. 1"
    assert registers.section_name("Page 2 › 4. Monitoring") == "4. Monitoring"


def test_a_gap_verdict_reaches_the_finding_without_its_candidate_marks():
    assert adapters._without_candidate_marks(
        "The policy requires review every two years [T1], not annually [T2, T5]."
    ) == "The policy requires review every two years, not annually."
