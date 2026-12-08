"""Framework 1e: one sign-off, read the same way for every kind that has one.

Five kinds carry a person's sign-off, and they are five acts — a row reviewed,
a finding confirmed for reporting, a ruleset approved, a document's analysis
reviewed, a file signed off. Each keeps its own write path. What they share is
read by ``app.sign_off``: who prepared it, who signed it and when, whether a
person or a run on the auditor's delegation, and — from the hash recorded at
the act — whether the content has changed since.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app import cycle_rulesets, document_analysis, document_schemas, documents, findings
from app import free_files, sign_off, workspaces
from app.agent import action_tools
from app.main import create_app
from test_cycle_rulesets import INVOICE_FIELDS, ORDER_FIELDS, _payload
from test_report import complete_finding_payload, linked_workspace


def _finding(ws, finding_id):
    return next(item for item in ws.findings if item["id"] == finding_id)


def _client_and_base(ws):
    return TestClient(create_app()), f"/api/workspaces/{ws.id}/sign-off"


# --------------------------------------------------------------------------- #
# RCM rows: reviewed
# --------------------------------------------------------------------------- #
def test_a_row_reviewed_reads_signed_until_it_is_edited(workspace_with_data):
    ws = workspace_with_data
    row = ws.add_rcm({"process": "Payables", "risk": "Duplicate payments", "risk_rating": "high"})
    ref = f"rcm:{row['id']}"
    client, base = _client_and_base(ws)

    opened = client.get(base, params={"ref": ref}).json()
    assert opened["state"] == "open" and opened["act"] == "reviewed"
    assert opened["signed_by"] is None

    signed = client.post(base, json={"ref": ref, "sha1": opened["sha1"]})
    assert signed.status_code == 200, signed.text
    signed = signed.json()
    assert signed["state"] == "signed"
    assert signed["signed_by"]["kind"] == "person"
    assert signed["signed_at"] and signed["sha1_at_sign_off"] == signed["sha1"]

    # The grid sends the status back with every edit: that is not a new review.
    ws = ws.reload()
    ws.update_rcm(row["id"], {"review_status": "reviewed", "risk": "Duplicate or split payments"})
    moved = sign_off.of(ws.reload(), ref)
    assert moved["state"] == "changed_since"
    assert moved["sha1_at_sign_off"] == signed["sha1_at_sign_off"]

    # Reviewed again, it is the row as it reads now.
    again = sign_off.sign(ws.reload(), ref)
    assert again["state"] == "signed" and again["sha1"] == moved["sha1"]

    withdrawn = client.post(f"{base}/withdraw", json={"ref": ref}).json()
    assert withdrawn["state"] == "open"
    stored = next(item for item in ws.reload().rcm if item["id"] == row["id"])
    assert "reviewed_sha1" not in stored and "reviewed_by" not in stored


def test_a_row_reviewed_before_the_hash_was_kept_is_unverified(workspace_with_data):
    ws = workspace_with_data
    row = ws.add_rcm({"process": "Payables", "risk": "Duplicate payments"})
    ws.update_rcm(row["id"], {"review_status": "reviewed"})
    ws = ws.reload()
    stored = next(item for item in ws.rcm if item["id"] == row["id"])
    stored.pop("reviewed_sha1")
    ws.save()

    state = sign_off.of(ws.reload(), f"rcm:{row['id']}")
    assert state["state"] == "unverified"
    # Reviewing it now records what it reads.
    assert sign_off.sign(ws.reload(), f"rcm:{row['id']}")["state"] == "signed"


def test_a_stale_read_is_refused(workspace_with_data):
    ws = workspace_with_data
    row = ws.add_rcm({"process": "Payables", "risk": "Duplicate payments"})
    client, base = _client_and_base(ws)
    refused = client.post(base, json={"ref": f"rcm:{row['id']}", "sha1": "0" * 40})
    assert refused.status_code == 409
    assert sign_off.of(ws.reload(), f"rcm:{row['id']}")["state"] == "open"


# --------------------------------------------------------------------------- #
# Findings: confirmed for reporting
# --------------------------------------------------------------------------- #
@pytest.fixture
def draft_finding(workspace_with_data):
    ws, rcm, procedure, execution, _analysis, anchor = linked_workspace(workspace_with_data)
    item = findings.add(
        ws,
        {**complete_finding_payload(rcm, procedure, execution, anchor), "auditor_confirmed": False},
    )
    return workspaces.load_workspace(ws.id), item


def test_a_finding_confirmed_through_the_route_is_a_persons(draft_finding):
    ws, item = draft_finding
    ref = f"finding:{item['id']}"
    client, base = _client_and_base(ws)

    assert client.get(base, params={"ref": ref}).json()["state"] == "open"
    confirmed = client.post(base, json={"ref": ref}).json()
    assert confirmed["state"] == "signed" and confirmed["act"] == "confirmed"
    assert confirmed["signed_by"]["kind"] == "person"
    assert _finding(ws.reload(), item["id"])["auditor_confirmed"] is True

    # Editing what it says moves it; confirming touches nothing it says.
    ws = ws.reload()
    record = _finding(ws, item["id"])
    record["title"] = "Duplicate invoices were paid twice"
    ws.save()
    assert sign_off.of(ws.reload(), ref)["state"] == "changed_since"

    withdrawn = client.post(f"{base}/withdraw", json={"ref": ref}).json()
    assert withdrawn["state"] == "open"
    assert not _finding(ws.reload(), item["id"])["auditor_confirmed"]


def test_a_finding_a_run_confirmed_never_reads_as_a_person(draft_finding):
    ws, item = draft_finding
    findings.confirm(ws, item["id"], confirmed_by="run_1", confirmed_by_kind="agent")
    state = sign_off.of(ws.reload(), f"finding:{item['id']}")
    assert state["state"] == "signed"
    assert state["signed_by"] == {"id": "run_1", "kind": "agent"}


# --------------------------------------------------------------------------- #
# Cycle rulesets: approved, and never withdrawn
# --------------------------------------------------------------------------- #
def test_a_ruleset_is_approved_once_and_a_superseded_one_awaits_no_one(workspace_with_data):
    ws = workspace_with_data
    document_schemas.save_schema(ws, "vendor_invoice", INVOICE_FIELDS)
    document_schemas.save_schema(ws, "purchase_order", ORDER_FIELDS)
    first = cycle_rulesets.save(ws, _payload())
    ref = f"cycle_ruleset:{first['ruleset_id']}"

    assert sign_off.of(ws, ref)["state"] == "open"
    approved = sign_off.sign(ws, ref)
    assert approved["state"] == "signed" and approved["withdrawable"] is False
    assert approved["detail"] == {"status": "approved"}
    with pytest.raises(workspaces.WorkspaceError, match="not withdrawn"):
        sign_off.withdraw(ws.reload(), ref)

    second = cycle_rulesets.save(ws.reload(), _payload(cycle_label="Successor"))
    cycle_rulesets.approve(ws.reload(), second["ruleset_id"], approved_by="auditor")
    superseded = sign_off.of(ws.reload(), ref)
    assert superseded["state"] == "not_applicable" and superseded["signed_by"] is None
    with pytest.raises(workspaces.WorkspaceError, match="not awaiting"):
        sign_off.sign(ws.reload(), ref)


# --------------------------------------------------------------------------- #
# Document analyses: reviewed
# --------------------------------------------------------------------------- #
def _analysed(ws) -> str:
    entry = documents.add_document(ws, "invoice.txt", b"Invoice INV-1 totalling 500.", category="evidence")
    extracted = documents.extract_document(ws, entry["id"])
    ws = workspaces.load_workspace(ws.id)
    document = next(item for item in ws.documents if item["id"] == entry["id"])
    document_analysis.persist_analysis(
        ws, document, extracted,
        {
            "summary_markdown": "Invoice.",
            "audit_notes_markdown": "None.",
            "citations": [{"id": "C1", "page": 1, "excerpt": "Invoice INV-1 totalling 500."}],
        },
        provider="test", model="test",
    )
    return str(entry["id"])


def test_an_analysis_reviewed_reads_changed_once_its_notes_are_overridden(workspace_with_data):
    ws = workspace_with_data
    unanalysed = documents.add_document(ws, "memo.txt", b"A memo.")
    assert sign_off.of(ws.reload(), f"document_analysis:{unanalysed['id']}")["state"] == "not_applicable"

    document_id = _analysed(ws)
    ref = f"document_analysis:{document_id}"
    ws = ws.reload()
    assert sign_off.of(ws, ref)["state"] == "open"
    reviewed = sign_off.sign(ws, ref)
    assert reviewed["state"] == "signed" and reviewed["signed_by"]["kind"] == "person"

    review = document_analysis.load_review(ws, document_id)
    document_analysis.patch_review(
        ws, document_id,
        {"review_revision": review["revision"], "audit_notes_markdown": "Amount not agreed to the ledger."},
    )
    assert sign_off.of(ws.reload(), ref)["state"] == "changed_since"

    # The document's file reads its analysis.
    summary = sign_off.of(ws.reload(), f"file:document.{document_id}")
    assert summary["state"] == "changed_since" and summary["changed_since"] == [ref]

    assert sign_off.withdraw(ws.reload(), ref)["state"] == "open"
    # Reviewing a reading is optional: unreviewed, its file owes nothing.
    assert sign_off.of(ws.reload(), f"file:document.{document_id}")["state"] == "not_applicable"


# --------------------------------------------------------------------------- #
# Free files: signed off
# --------------------------------------------------------------------------- #
def test_a_free_file_is_signed_off_through_the_route(workspace_with_data):
    ws = workspace_with_data
    record = free_files.add(
        ws, free_files.build(title="Request list", content="# Requests\n", content_type="markdown")
    )
    ref = f"file:{record['id']}"
    client, base = _client_and_base(ws)

    opened = client.get(base, params={"ref": ref}).json()
    assert opened["state"] == "open" and opened["prepared_by"]["by"] == "person"
    signed = client.post(base, json={"ref": ref, "sha1": opened["sha1"]}).json()
    assert signed["state"] == "signed" and signed["act"] == "signed_off"

    ws = ws.reload()
    free_files.revise(ws, record["id"], expected_sha1=signed["sha1"], content="# Requests\n- Bank letters\n")
    assert sign_off.of(ws.reload(), ref)["state"] == "changed_since"

    # Reading the file carries its sign-off, read as every other kind's is.
    read = TestClient(create_app()).get(f"/api/workspaces/{ws.id}/files/{record['id']}").json()
    assert read["sign_off"]["state"] == "changed_since"
    assert read["review"]["state"] == "changed_since_sign_off"


# --------------------------------------------------------------------------- #
# Projected files and the agent's read
# --------------------------------------------------------------------------- #
def test_the_matrix_file_is_reviewed_as_the_matrix(workspace_with_data):
    ws = workspace_with_data
    first = ws.add_rcm({"process": "Payables", "risk": "Duplicate payments"})
    ws.add_rcm({"process": "Payables", "risk": "Payments to unapproved vendors"})
    ws = ws.reload()
    assert sign_off.of(ws, "file:rcm.default")["state"] == "open"

    # A row reviewed on its own does not review the matrix.
    sign_off.sign(ws, f"rcm:{first['id']}")
    summary = sign_off.of(ws.reload(), "file:rcm.default")
    assert summary["state"] == "open" and summary["records"] == 2

    signed = sign_off.sign(ws.reload(), "file:rcm.default")
    assert signed["ref"] == "rcm_matrix:default" and signed["state"] == "signed"
    assert sign_off.of(ws.reload(), "file:rcm.default")["state"] == "signed"


def test_the_agent_reads_a_sign_off_and_has_no_way_to_make_one(workspace_with_data):
    ws = workspace_with_data
    row = ws.add_rcm({"process": "Payables", "risk": "Duplicate payments"})
    session = action_tools.ActionToolSession(ws.reload(), [])

    got = session.dispatch("get_artifact", {"ref": f"rcm:{row['id']}"})
    assert got["sign_off"]["state"] == "open"

    from app.agent import actions

    names = {item.type for item in actions.REGISTRY.all()}
    assert not any("sign_off" in name or "confirm_finding" in name for name in names)


def test_a_kind_without_a_sign_off_says_which_kinds_have_one(workspace_with_data):
    with pytest.raises(workspaces.WorkspaceError, match="the kinds that do are"):
        sign_off.of(workspace_with_data, "datatest:T1")
