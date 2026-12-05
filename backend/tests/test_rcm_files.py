"""Several risk and control matrices (framework 4f).

The default matrix needs no record: a row without ``file_id`` is in it. Another
matrix is a native file whose rows carry its id. Each is its own criteria file
and has its own cycle; a draft of one never reaches another's rows, a drafted
matrix gets units of its own, and each matrix's rules are approved and in force
on their own.
"""

from __future__ import annotations

import io

import httpx2 as httpx
import polars as pl
import pytest

from app import criteria, engagement_files, rcm_files, workspaces
from app.agent import file_graph, workflow
from app.agent import capabilities as audit_capabilities
from app.agent.executors import planning as planning_executor
from app.main import create_app


def _engagement():
    ws = workspaces.create_workspace("Two matrices")
    drafted = ws.add_rcm({"process": "Accounts payable", "risk": "Duplicate payments"})
    matrix = rcm_files.create(ws, title="Payroll matrix")
    imported = ws.add_rcm(
        {"process": "Payroll", "risk": "Ghost employees on the payroll", "file_id": matrix["id"]}
    )
    return ws, matrix, drafted, imported


def test_a_matrix_is_a_native_file_its_rows_name():
    ws, matrix, drafted, imported = _engagement()

    reloaded = workspaces.load_workspace(ws.id)
    assert [row.get("file_id") for row in reloaded.rcm] == [None, matrix["id"]]
    assert [(entry["id"], entry["rows"]) for entry in rcm_files.instances(reloaded)] == [
        ("default", 1),
        (matrix["id"], 1),
    ]
    assert (reloaded.root / "Files" / "Risk and control matrices").is_dir()
    # Listed as two files, each with its own rows.
    files = {item["id"]: item for item in engagement_files.list_files(reloaded)}
    assert files["rcm.default"]["members"] == [f"rcm:{drafted['id']}"]
    assert files[f"rcm.{matrix['id']}"]["members"] == [f"rcm:{imported['id']}"]
    assert files[f"rcm.{matrix['id']}"]["title"] == "Payroll matrix"


def test_each_matrix_is_its_own_criteria_file():
    ws, matrix, drafted, imported = _engagement()

    by_ref = criteria.by_ref(ws, procedures=False)
    assert by_ref[f"rcm:{drafted['id']}"].file_id == "rcm.default"
    assert by_ref[f"rcm:{imported['id']}"].file_id == f"rcm.{matrix['id']}"
    assert criteria.sources(ws) == ["rcm.default", f"rcm.{matrix['id']}"]

    criteria.set_sources(ws, [f"rcm.{matrix['id']}"])
    assert [item.ref for item in criteria.items(ws, procedures=False, files=criteria.sources(ws))] == [
        f"rcm:{imported['id']}"
    ]
    # Declaring only the second matrix still uses the RCM kind: nothing excluded.
    assert "planning.rcm_ready" not in file_graph.excluded_outcomes(ws)


def test_drafting_reads_and_matches_the_default_matrix_only():
    ws, matrix, drafted, imported = _engagement()

    assert rcm_files.drafted_rows(ws) == [drafted]
    # A draft restating the imported risk does not revise the imported row.
    spec = {"process": "Payroll", "risk": "Ghost employees on the payroll"}
    match, _ = planning_executor.match_rcm_revision(
        ws, spec, planning_executor.rcm_semantic_id(spec)
    )
    assert match is None
    readiness = audit_capabilities.REGISTRY.get("planning.rcm_ready").readiness(
        ws, {"target_refs": ["workspace:current"]}
    )
    assert readiness.details.get("artifact_count") == 1
    # Asking for the second matrix by file runs nothing, and says why.
    plan = file_graph.plan(ws, [f"rcm.{matrix['id']}"])
    assert plan.outcomes == ()
    assert "nothing in a workflow drafts it" in plan.notes[0]


def test_rows_in_a_matrix_kept_by_hand_draft_nothing():
    """6d re-run, P10: testing two rows just moved into an undrafted matrix
    redrafted the default matrix, because the default held none of them."""

    ws, matrix, drafted, imported = _engagement()
    rcm_ready = audit_capabilities.REGISTRY.get("planning.rcm_ready")
    scope = {"target_refs": [f"rcm:{imported['id']}"]}

    assert rcm_ready.readiness(ws, scope).satisfied
    assert rcm_ready.expand_units(ws, scope) == []
    # A row of the default in scope is still the default's to draft.
    both = {"target_refs": [f"rcm:{imported['id']}", f"rcm:{drafted['id']}"]}
    assert [unit.id for unit in rcm_ready.expand_units(ws, both)] == ["rcm"]


def test_rows_move_and_a_matrix_goes_only_once_empty():
    ws, matrix, drafted, imported = _engagement()

    with pytest.raises(workspaces.WorkspaceError):
        rcm_files.delete(ws, matrix["id"])
    rcm_files.move(ws, [imported["id"]], "default")
    assert rcm_files.instance_of(workspaces.load_workspace(ws.id).rcm[1]) == "default"
    rcm_files.delete(ws, matrix["id"])
    assert [entry["id"] for entry in rcm_files.instances(workspaces.load_workspace(ws.id))] == ["default"]
    with pytest.raises(workspaces.WorkspaceError):
        rcm_files.delete(ws, "default")
    with pytest.raises(workspaces.WorkspaceError):
        ws.add_rcm({"risk": "Orphan", "file_id": "MTX-NOPE"})


@pytest.mark.anyio
async def test_a_workbook_is_imported_into_a_new_matrix():
    ws = workspaces.create_workspace("Imported matrix workbook")
    existing = ws.add_rcm({"process": "Accounts payable", "risk": "Duplicate payments"})
    buffer = io.BytesIO()
    pl.DataFrame(
        {
            "id": [existing["id"], ""],
            "process": ["Accounts payable", "Treasury"],
            "risk": ["Duplicate payments", "Unauthorised transfers"],
            "control": ["Duplicate check", "Dual signatories"],
        }
    ).write_excel(buffer)
    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        created = await client.post(f"/api/workspaces/{ws.id}/rcm/files", json={"title": "Treasury"})
        assert created.status_code == 200, created.text
        matrix = created.json()["id"]
        imported = await client.post(
            f"/api/workspaces/{ws.id}/rcm/import",
            params={"matrix": matrix},
            files={"file": ("treasury.xlsx", buffer.getvalue())},
        )
        listing = await client.get(f"/api/workspaces/{ws.id}/rcm/files")
        rows = await client.get(f"/api/workspaces/{ws.id}/rcm", params={"file": matrix})

    assert imported.status_code == 200, imported.text
    assert (imported.json()["added"], imported.json()["updated"]) == (1, 1)
    assert [entry["rows"] for entry in listing.json()["items"]] == [1, 1]
    assert [row["risk"] for row in rows.json()["items"]] == ["Unauthorised transfers"]
    # The known row was updated where it stands, not moved.
    assert rcm_files.instance_of(workspaces.load_workspace(ws.id).rcm[0]) == "default"


def test_the_imported_matrix_is_left_alone_by_a_file_driven_report():
    ws, matrix, drafted, imported = _engagement()
    criteria.set_sources(ws, [f"rcm.{matrix['id']}"])

    plan = file_graph.plan(ws, ["report.default"])
    result = workflow.materialize(
        audit_capabilities.REGISTRY,
        ws,
        list(plan.outcomes),
        {"target_refs": ["workspace:current"], **plan.context},
    )
    assert "report.working_draft" in [stage["capability"] for stage in result.stages]


def test_a_matrix_holds_its_own_steps():
    ws, matrix, drafted, imported = _engagement()

    summary = rcm_files.set_cycle(
        ws, matrix["id"], {"name": "Payroll", "steps": [{"name": "Hire"}, {"name": "Payroll"}]}
    )
    assert [step["name"] for step in summary["cycle"]["steps"]] == ["Hire", "Payroll"]
    reloaded = workspaces.load_workspace(ws.id)
    stored = rcm_files.cycle(reloaded, matrix["id"])
    assert stored["created_by"] == "user"
    assert stored["provenance"]["produced_by"]["by"] == "person"
    # The default's cycle is the engagement's, untouched and not written here.
    assert rcm_files.cycle(reloaded, "default") == {}
    with pytest.raises(workspaces.WorkspaceError):
        rcm_files.set_cycle(reloaded, "default", {"name": "X", "steps": [{"name": "A"}]})
    # Steps only: binding documents to a step is the designed cycle's.
    with pytest.raises(workspaces.WorkspaceError):
        rcm_files.set_cycle(
            reloaded,
            matrix["id"],
            {"name": "Payroll", "steps": [{"name": "Hire", "populations": [{"table": "nope"}]}]},
        )


def test_an_imported_workbook_gives_an_empty_matrix_its_processes_as_stages():
    ws = workspaces.create_workspace("Stages from a workbook")
    matrix = rcm_files.create(ws, title="Payroll")
    rows = [
        {"process": "Hire", "risk": "Fictitious employee added"},
        {"process": "Pay", "risk": "Pay above the approved rate"},
        {"process": "Hire", "risk": "Hire without approval"},
    ]

    result = rcm_files.import_rows(ws, matrix["id"], rows)

    assert result["cycle_steps"] == 2
    shape = rcm_files.cycle(workspaces.load_workspace(ws.id), matrix["id"])
    assert (shape["name"], [step["name"] for step in shape["steps"]]) == ("Payroll", ["Hire", "Pay"])
    # A matrix that has stages keeps them; a later import adds rows only.
    again = rcm_files.import_rows(ws, matrix["id"], [{"process": "Leave", "risk": "Unrecorded leave"}])
    assert again["cycle_steps"] == 0
    assert len(rcm_files.cycle(ws, matrix["id"])["steps"]) == 2
    # A process longer than a step's name leaves the rows outside a cycle
    # rather than cutting the step short of the process its rows name.
    other = rcm_files.create(ws, title="Long names")
    assert rcm_files.import_rows(ws, other["id"], [{"process": "x" * 80, "risk": "Long"}])["cycle_steps"] == 0
    assert rcm_files.cycle(ws, other["id"]) == {}


# --------------------------------------------------------------------------- #
# 2b: a drafted matrix is drafted for its focus
# --------------------------------------------------------------------------- #
def _drafting_engagement():
    ws = workspaces.create_workspace("Drafted matrices")
    ws.add_table("po_data.csv", b"PO_NUMBER,AMOUNT\nP1,10\n")
    ws.update_planning(
        {"apm_markdown": "# Engagement\n\n## Process flow\nPurchase to pay, and payroll."},
        agent=True,
    )
    matrix = rcm_files.create(
        ws, title="Payroll", description="Hire to pay, for salaried staff.", drafted=True
    )
    # Imported, not drafted: nothing in a workflow writes it.
    rcm_files.create(ws, title="Client framework")
    return workspaces.load_workspace(ws.id), matrix["id"]


def _commit_cycle(ws, matrix, shape):
    from app.agent.executors import EXECUTORS, ExecutorRequest
    from app.agent.executors.planning import CycleExecutorTarget
    from app.workspace_transactions import parent_hashes

    request = ExecutorRequest(
        executor_id="planning.cycle",
        capability_id="planning.cycle_ready",
        unit_id=rcm_files.unit_id("cycle", matrix),
        proposal=shape,
        expected_revision=ws.revision,
        expected_parents=parent_hashes(ws, ["planning:apm"]),
        activity={"artifact_refs": [rcm_files.cycle_ref(matrix)]},
    )
    target = CycleExecutorTarget(ws, "run-cycle", matrix=matrix)
    return EXECUTORS.execute(request, target), target.workspace


def _commit_rows(ws, matrix, rows):
    from app.agent.executors import EXECUTORS, ExecutorRequest
    from app.agent.executors.planning import RcmExecutorTarget
    from app.workspace_transactions import parent_hashes

    request = ExecutorRequest(
        executor_id="planning.rcm",
        capability_id="planning.rcm_ready",
        unit_id=rcm_files.unit_id("rcm", matrix),
        proposal={"rows": rows},
        expected_revision=ws.revision,
        expected_parents=parent_hashes(ws, ["planning:apm", rcm_files.cycle_ref(matrix)]),
        activity={"artifact_refs": ["planning:apm"]},
    )
    target = RcmExecutorTarget(ws, "run-rcm", matrix=matrix)
    return EXECUTORS.execute(request, target), target.workspace


def _units(capability_id, ws):
    capability = audit_capabilities.REGISTRY.get(capability_id)
    return [unit.id for unit in capability.expand_units(ws, {})]


def test_each_drafted_matrix_gets_its_own_cycle_unit_and_commit():
    ws, matrix = _drafting_engagement()
    cycle_ready = audit_capabilities.REGISTRY.get("planning.cycle_ready")

    assert cycle_ready.readiness(ws, {}).state == "missing"
    # The default's unit id is what it always was; the drafted matrix gets
    # its own, and the imported one none.
    assert _units("planning.cycle_ready", ws) == ["cycle", f"cycle.{matrix}"]

    default_shape = {
        "name": "Procure-to-pay",
        "steps": [{"name": "Purchase order", "populations": [{"table": "po_data", "anchor": True}]}],
        "cross_cutting": None,
    }
    _, ws = _commit_cycle(ws, "default", default_shape)
    receipt, ws = _commit_cycle(
        ws, matrix, {"name": "Payroll", "steps": [{"name": "Hire"}, {"name": "Pay"}], "cross_cutting": None}
    )

    assert list(receipt.artifact_refs) == [f"planning:cycle.{matrix}"]
    assert [step["name"] for step in ws.planning["cycle"]["steps"]] == ["Purchase order"]
    stored = rcm_files.cycle(workspaces.load_workspace(ws.id), matrix)
    assert [step["name"] for step in stored["steps"]] == ["Hire", "Pay"]
    assert stored["created_by"] == "agent"
    assert cycle_ready.readiness(ws, {}).state == "satisfied"
    # Every cycle ready: a forced redesign is the default's alone, as before.
    assert _units("planning.cycle_ready", ws) == ["cycle"]


def test_a_drafted_matrix_gets_rows_of_its_own_and_never_revises_anothers():
    ws, matrix = _drafting_engagement()
    _, ws = _commit_cycle(
        ws, matrix, {"name": "Payroll", "steps": [{"name": "Hire"}], "cross_cutting": None}
    )
    default_row = ws.add_rcm({"process": "Hire", "risk": "Fictitious employee added", "control": "HR approval"})

    rcm_ready = audit_capabilities.REGISTRY.get("planning.rcm_ready")
    assert _units("planning.rcm_ready", ws) == [f"rcm.{matrix}"]
    unit = audit_capabilities.REGISTRY.get("planning.rcm_ready").expand_units(ws, {})[0]
    assert unit.parent_refs == ("planning:apm", f"planning:cycle.{matrix}")

    # The same risk the default matrix holds: drafted into this matrix as its
    # own row, not matched against the default's.
    receipt, ws = _commit_rows(
        ws,
        matrix,
        [{"process": "Hire", "risk": "Fictitious employee added", "control": "Offer signed by HR",
          "risk_rating": "high", "control_type": "preventive",
          "control_attributes": [{
              "key": "offer_signed", "assertion": "Existence",
              "requirement": "A signed offer precedes the first payroll.",
              "evidence_kind": "manual_inspection",
          }]}],
    )
    created = [row for row in ws.rcm if row["id"] != default_row["id"]]
    assert [row.get("file_id") for row in created] == [matrix]
    assert receipt.output["rows"][0]["action"] == "created"
    assert ws.rcm[0]["control"] == "HR approval"
    # Stamped against its own matrix's cycle.
    assert f"planning:cycle.{matrix}" in created[0]["workflow_parents"]
    assert rcm_ready.readiness(ws, {}).state == "satisfied"
    # Reshaping its cycle makes its rows stale, and only its rows.
    rcm_files.set_cycle(ws, matrix, {"name": "Payroll", "steps": [{"name": "Onboard"}]})
    readiness = rcm_ready.readiness(workspaces.load_workspace(ws.id), {})
    assert readiness.state == "stale"
    assert readiness.reasons[0].startswith("Payroll: ")


# --------------------------------------------------------------------------- #
# 2c: each matrix's rules
# --------------------------------------------------------------------------- #
_DEAL_FIELDS = [
    {"name": "deal_reference", "role": "identifier", "value_type": "identifier",
     "cardinality": "one", "verbatim": True, "confidence": "high"},
    {"name": "principal", "role": "attribute", "value_type": "number",
     "cardinality": "one", "verbatim": True, "confidence": "high"},
]
_CONFIRMATION_FIELDS = [
    {"name": "counterparty_reference", "role": "identifier", "value_type": "identifier",
     "cardinality": "one", "verbatim": True, "confidence": "high"},
    {"name": "transaction_amount", "role": "attribute", "value_type": "number",
     "cardinality": "one", "verbatim": True, "confidence": "high"},
]


def _rules(label):
    return {
        "cycle_label": label,
        "roles": [
            {"name": "deal", "document_type": "treasury_deal_ticket", "cardinality": "one"},
            {"name": "confirmation", "document_type": "fx_contract", "cardinality": "one"},
        ],
        "anchor": {"table": "deals", "column": "DEAL_ID", "role": "deal", "field": "deal_reference"},
        "join_keys": [{
            "id": "jk_deal",
            "left": {"role": "deal", "field": "deal_reference"},
            "right": {"role": "confirmation", "field": "counterparty_reference"},
            "match": "normalized_equal",
            "rationale": "A confirmation cites the deal it confirms.",
        }],
        "assertions": [{
            "id": "as_amount",
            "label": "Principal agrees to the confirmed amount",
            "requirement": "The confirmed amount is the principal dealt.",
            "left": {"role": "deal", "field": "principal"},
            "right": {"role": "confirmation", "field": "transaction_amount"},
        }],
    }


def _rules_engagement():
    from app import document_schemas

    ws = workspaces.create_workspace("Rules per matrix")
    document_schemas.save_schema(ws, "treasury_deal_ticket", _DEAL_FIELDS)
    document_schemas.save_schema(ws, "fx_contract", _CONFIRMATION_FIELDS)
    ws.add_table("deals.csv", pl.DataFrame({"DEAL_ID": ["TD-1", "TD-2"]}).write_csv().encode())
    matrix = rcm_files.create(ws, title="Settlement", drafted=True)
    return workspaces.load_workspace(ws.id), matrix["id"]


def test_rules_are_approved_and_in_force_per_matrix():
    from app import cycle_rulesets

    ws, matrix = _rules_engagement()
    default = cycle_rulesets.save(ws, _rules("Dealing"), proposed_by="agent")
    other = cycle_rulesets.save(ws, _rules("Settlement"), proposed_by="agent", matrix=matrix)

    assert other["matrix"] == matrix and "matrix" not in default
    assert [r["ruleset_id"] for r in cycle_rulesets.list_rulesets(ws, matrix)] == [other["ruleset_id"]]
    cycle_rulesets.approve(ws, default["ruleset_id"], approved_by="auditor")
    cycle_rulesets.approve(ws, other["ruleset_id"], approved_by="auditor")

    # Approving one matrix's rules supersedes nothing in the other.
    assert cycle_rulesets.effective(ws)["ruleset_id"] == default["ruleset_id"]
    assert cycle_rulesets.effective(ws, matrix)["ruleset_id"] == other["ruleset_id"]
    assert cycle_rulesets.load(ws, default["ruleset_id"])["status"] == "approved"
    # A replacement keeps the matrix it was proposed for.
    successor = cycle_rulesets.save(ws, _rules("Settlement v2"), proposed_by="agent", matrix=matrix)
    assert cycle_rulesets.effective_beside(ws, successor)["ruleset_id"] == other["ruleset_id"]


def test_the_gate_approves_each_matrixs_rules_in_auto_mode_only():
    from app import cycle_rulesets
    from app.agent.capabilities import tests as test_capabilities

    ws, matrix = _rules_engagement()
    default = cycle_rulesets.save(ws, _rules("Dealing"), proposed_by="agent")
    cycle_rulesets.approve(ws, default["ruleset_id"], approved_by="auditor")
    pending = cycle_rulesets.save(ws, _rules("Settlement"), proposed_by="agent", matrix=matrix)
    gate = audit_capabilities.REGISTRY.get("tests.cycle_ruleset_approved")

    # The default's rules are in force; the second matrix's wait.
    auto = gate.readiness(ws, {"permission_mode": False})
    assert auto.state == "missing" and auto.details["matrices"] == [matrix]
    assert auto.reasons[0].startswith("Settlement: ")
    units = gate.expand_units(ws, {"permission_mode": False})
    assert [unit.input_payload["ruleset_id"] for unit in units] == [pending["ruleset_id"]]
    assert units[0].title == "Approve the cycle rules for Settlement"
    assert gate.expand_units(ws, {}) == []
    assert test_capabilities._pending_ruleset(ws) is None
    assert test_capabilities._pending_ruleset(ws, matrix)["ruleset_id"] == pending["ruleset_id"]


def test_the_gate_named_rows_approves_only_the_rules_they_are_tested_under():
    """A run writing one row's tests approves that row's rules, not every matrix's."""

    from app import cycle_rulesets

    ws, matrix = _rules_engagement()
    by_hand = rcm_files.create(ws, title="Vendor eligibility")["id"]
    rows = {
        name: ws.add_rcm({"process": "Settlement", "risk": f"{name} risk", "control": "Checked"})["id"]
        for name in ("default", "drafted", "by_hand")
    }
    ws.save()
    rcm_files.move(ws, [rows["drafted"]], matrix)
    rcm_files.move(ws, [rows["by_hand"]], by_hand)
    ws = workspaces.load_workspace(ws.id)
    own = cycle_rulesets.save(ws, _rules("Dealing"), proposed_by="agent")["ruleset_id"]
    other = cycle_rulesets.save(ws, _rules("Settlement"), proposed_by="agent", matrix=matrix)["ruleset_id"]
    gate = audit_capabilities.REGISTRY.get("tests.cycle_ruleset_approved")

    def approves(*names: str) -> list[str]:
        scope = {"permission_mode": False, "target_refs": [f"rcm:{rows[name]}" for name in names]}
        return [unit.input_payload["ruleset_id"] for unit in gate.expand_units(ws, scope)]

    assert approves("default") == [own]
    assert approves("drafted") == [other]
    # A matrix kept by hand has no rules of its own: its rows answer to the default's.
    assert approves("by_hand") == [own]
    assert approves("default", "drafted", "by_hand") == [own, other]
    assert not gate.readiness(ws, {"permission_mode": False, "target_refs": [f"rcm:{rows['drafted']}"]}).satisfied


def test_a_rows_cycle_test_reads_its_own_matrixs_rules():
    from app import cycle_linking, cycle_rulesets

    ws, matrix = _rules_engagement()
    other = cycle_rulesets.save(ws, _rules("Settlement"), proposed_by="agent", matrix=matrix)
    cycle_rulesets.approve(ws, other["ruleset_id"], approved_by="auditor")

    # The default has no rules; the second matrix's are what its rows build on.
    assert cycle_linking.candidate(ws)["reason"] == "no_approved_ruleset"
    assert cycle_linking.candidate(ws, matrix).get("reason") != "no_approved_ruleset"
    row = ws.add_rcm({"process": "Settle", "risk": "Unconfirmed settlement", "file_id": matrix})
    default_row = ws.add_rcm({"process": "Deal", "risk": "Unconfirmed deal"})
    assert _awaits(ws, row) is True
    assert _awaits(ws, default_row) is False


def _awaits(ws, row):
    """Whether a cycle-attributed row with a fallback test now has rules to be
    answered with — read from its own matrix's rules."""

    from app.agent.capabilities import tests as test_capabilities

    attributed = {**row, "control_attributes": [{"evidence_kind": "transaction_cycle"}]}
    return test_capabilities._awaits_cycle_test(ws, attributed, [{"test_kind": "qa"}])


def test_a_drafted_matrix_is_a_file_its_cycle_and_rules_belong_to():
    from app import cycle_rulesets

    ws, matrix = _rules_engagement()
    rcm_files.set_cycle(ws, matrix, {"name": "Settlement", "steps": [{"name": "Confirm"}]})
    ruleset = cycle_rulesets.save(ws, _rules("Settlement"), proposed_by="agent", matrix=matrix)

    files = {item["id"]: item for item in engagement_files.list_files(workspaces.load_workspace(ws.id))}
    members = files[f"rcm.{matrix}"]["members"]
    assert f"planning:cycle.{matrix}" in members
    assert f"cycle_ruleset:{ruleset['ruleset_id']}" in members
    assert files[f"rcm.{matrix}"]["title"] == "Settlement"
    # Named, it is brought up to date by the matrix stage.
    assert file_graph.plan(ws, [f"rcm.{matrix}"]).outcomes == ("planning.rcm_ready",)


# --------------------------------------------------------------------------- #
# 3: a matrix records what it covers, and drafting reads only that
# --------------------------------------------------------------------------- #
def _scoped_engagement(monkeypatch):
    from app import document_classification, document_schemas, documents

    ws = workspaces.create_workspace("Scoped matrices")
    ws.add_table("payroll.csv", b"EMP,PAY\nE1,10\n")
    ws.add_table("invoices.csv", b"INV,AMOUNT\nI1,10\n")
    document_schemas.save_schema(ws, "treasury_deal_ticket", _DEAL_FIELDS)
    document_schemas.save_schema(ws, "fx_contract", _CONFIRMATION_FIELDS)
    deal = documents.add_document(ws, "deal.txt", b"Deal ticket TD-1")
    confirmation = documents.add_document(ws, "confirmation.txt", b"Confirmation of TD-1")
    types = {deal["id"]: "treasury_deal_ticket", confirmation["id"]: "fx_contract"}
    # The documents' types, as classification would have recorded them.
    monkeypatch.setattr(
        document_classification, "transaction_evidence", lambda w: list(w.documents)
    )
    monkeypatch.setattr(
        document_classification, "document_type", lambda w, document_id: types.get(document_id, "")
    )
    ws = workspaces.load_workspace(ws.id)
    return ws, deal["id"], confirmation["id"]


def test_a_matrix_records_what_it_covers(monkeypatch):
    from app import analysis_memos

    ws, deal, _confirmation = _scoped_engagement(monkeypatch)
    matrix = rcm_files.create(
        ws, title="Dealing", drafted=True, scope={"tables": ["payroll"], "documents": [deal, deal]}
    )

    assert matrix["scope"] == {"tables": ["payroll"], "documents": [deal]}
    assert rcm_files.scope(workspaces.load_workspace(ws.id), matrix["id"]) == matrix["scope"]
    assert rcm_files.scope(ws, "default") == {}
    with pytest.raises(workspaces.WorkspaceError, match="Table 'ledger'"):
        rcm_files.update(ws, matrix["id"], scope={"tables": ["ledger"]})

    # The memos follow its tables: the engagement-wide memo covers more than
    # the matrix does, so a matrix over payroll draws on payroll's memo alone.
    analysis_memos.put(ws, {"id": analysis_memos.DEFAULT_ID, "markdown": "Every table."})
    assert rcm_files.scoped_memos(ws, matrix["id"]) == []
    analysis_memos.put(ws, {"id": "M-PAY", "tables": ["payroll"], "markdown": "Payroll."})
    analysis_memos.put(ws, {"id": "M-INV", "tables": ["invoices"], "markdown": "Invoices."})
    assert rcm_files.scoped_memos(ws, matrix["id"]) == ["M-PAY"]
    rcm_files.update(ws, matrix["id"], scope={"memos": ["M-INV"]})
    assert rcm_files.scoped_memos(ws, matrix["id"]) == ["M-INV"]
    # Covering everything again is an empty scope.
    rcm_files.update(ws, matrix["id"], scope={})
    assert rcm_files.scope(ws, matrix["id"]) == {} and rcm_files.scoped_memos(ws, matrix["id"]) is None


def test_drafting_a_matrix_reads_only_what_it_covers(monkeypatch):
    from app.agent.context import adapters

    ws, deal, confirmation = _scoped_engagement(monkeypatch)
    matrix = rcm_files.create(
        ws, title="Dealing", drafted=True, scope={"tables": ["payroll"], "documents": [deal]}
    )["id"]

    def tables(scope):
        return sorted(c.metadata["table"] for c in scope.candidates[adapters.CYCLE_TABLE_METADATA_SOURCE_ID])

    def types(scope):
        return [
            item for c in scope.candidates[adapters.CYCLE_SCHEMA_SOURCE_ID]
            for item in c.metadata["document_types"]
        ]

    scoped, whole = adapters.cycle_scope(ws, matrix=matrix), adapters.cycle_scope(ws)
    assert tables(scoped) == ["payroll"] and tables(whole) == ["invoices", "payroll"]
    assert types(scoped) == ["treasury_deal_ticket"]
    assert sorted(types(whole)) == ["fx_contract", "treasury_deal_ticket"]

    drafted = adapters.rcm_scope(ws, matrix=matrix)
    refs = [c.source_ref for c in drafted.candidates[adapters.RCM_DOCUMENT_SOURCE_ID]]
    assert any(deal in ref for ref in refs) and not any(confirmation in ref for ref in refs)
    assert sorted(
        c.metadata["table"] for c in drafted.candidates[adapters.RCM_TABLE_METADATA_SOURCE_ID]
    ) == ["payroll"]


def test_a_matrix_reads_the_memorandums_analytics_for_its_memos_only():
    from app import analysis_memos, apm_analytics
    from app.agent.context import adapters

    ws = workspaces.create_workspace("Memos per matrix")
    ws.add_table("payroll.csv", b"EMP,PAY\nE1,10\n")
    ws.add_table("invoices.csv", b"INV,AMOUNT\nI1,10\n")
    payroll = "## What the analysis found\n\n### Ghost employees\n\nTwo."
    invoices = "## What the analysis found\n\n### Duplicate invoices\n\nThree."
    analysis_memos.put(ws, {"id": "M-PAY", "title": "Payroll memo", "tables": ["payroll"], "markdown": payroll})
    analysis_memos.put(ws, {"id": "M-INV", "title": "Invoices memo", "tables": ["invoices"], "markdown": invoices})
    apm = "# Memorandum\n\n## Data analytics performed\n\nx\n\n## Key risks\n\nPayments.\n"
    ws.update_planning(
        {"apm_markdown": apm_analytics.splice(apm, analysis_memos.splice_inputs(ws))}, agent=True
    )
    matrix = rcm_files.create(ws, title="Payroll", drafted=True, scope={"tables": ["payroll"]})["id"]
    everything = rcm_files.create(ws, title="Treasury", drafted=True)["id"]

    whole = adapters._apm_for_model(ws)
    assert "Ghost employees" in whole and "Duplicate invoices" in whole
    narrowed = adapters._apm_for_model(ws, matrix)
    assert "Ghost employees" in narrowed and "Duplicate invoices" not in narrowed
    assert "Invoices memo" not in narrowed and "Payments." in narrowed
    # A matrix naming nothing reads every memo.
    assert adapters._apm_for_model(ws, everything) == whole
    # A memo rewritten since the memorandum took it is not the one there: the
    # matrix reads that none of its memos is in the memorandum.
    analysis_memos.put(
        ws, {"id": "M-PAY", "title": "Payroll memo", "tables": ["payroll"], "markdown": payroll + " Edited."}
    )
    assert apm_analytics.NO_MEMO_IN_SCOPE in adapters._apm_for_model(ws, matrix)


def test_a_changed_scope_makes_a_drafted_cycle_stale():
    from app.agent.capabilities import planning as planning_capabilities

    ws, matrix = _drafting_engagement()
    _, ws = _commit_cycle(
        ws, matrix, {"name": "Payroll", "steps": [{"name": "Hire"}], "cross_cutting": None}
    )
    assert planning_capabilities.matrix_cycle_readiness(ws, matrix).state == "satisfied"

    rcm_files.update(ws, matrix, scope={"tables": ["po_data"]})
    ws = workspaces.load_workspace(ws.id)
    stale = planning_capabilities.matrix_cycle_readiness(ws, matrix)
    assert stale.state == "stale" and "scope" in stale.reasons[0]
    # The default has no cycle in this engagement either; the matrix is due again.
    assert _units("planning.cycle_ready", ws) == ["cycle", f"cycle.{matrix}"]

    # Drafted again for what it covers now, it is current.
    _, ws = _commit_cycle(
        ws, matrix, {"name": "Payroll", "steps": [{"name": "Hire"}], "cross_cutting": None}
    )
    assert rcm_files.cycle(ws, matrix)["scope_sha1"] == rcm_files.scope_sha1(ws, matrix)
    assert planning_capabilities.matrix_cycle_readiness(ws, matrix).state == "satisfied"


@pytest.mark.anyio
async def test_the_cycle_page_draws_and_reviews_one_matrixs_cycle():
    from app import cycle_rulesets

    ws, matrix = _rules_engagement()
    rcm_files.set_cycle(ws, matrix, {"name": "Settlement", "steps": [{"name": "Confirm"}]})
    ws.update_planning({"cycle": {"name": "Dealing", "steps": [{"name": "Deal"}]}})
    default = cycle_rulesets.save(ws, _rules("Dealing"), proposed_by="agent")
    other = cycle_rulesets.save(ws, _rules("Settlement"), proposed_by="agent", matrix=matrix)

    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        root = f"/api/workspaces/{ws.id}"
        drawn = (await client.get(f"{root}/planning/cycle/graph", params={"matrix": matrix})).json()
        engagement = (await client.get(f"{root}/planning/cycle/graph")).json()
        listed = (await client.get(f"{root}/cycle-rulesets", params={"matrix": matrix})).json()
        every = (await client.get(f"{root}/cycle-rulesets")).json()
        missing = await client.get(f"{root}/planning/cycle/graph", params={"matrix": "MTX-NONE"})

    assert [step["name"] for step in drawn["steps"]] == ["Confirm"]
    assert drawn["ruleset"]["ruleset_id"] == other["ruleset_id"]
    assert [step["name"] for step in engagement["steps"]] == ["Deal"]
    assert engagement["ruleset"]["ruleset_id"] == default["ruleset_id"]
    assert [item["ruleset_id"] for item in listed["items"]] == [other["ruleset_id"]]
    assert len(every["items"]) == 2
    # The review names each ruleset's matrix once there are several.
    assert every["matrix_titles"] == {"default": "Risk and control matrix", matrix: "Settlement"}
    assert missing.status_code >= 400


def test_a_scoped_rows_tests_are_written_against_what_its_matrix_covers(monkeypatch):
    from app.agent.context import adapters

    ws, deal, _confirmation = _scoped_engagement(monkeypatch)
    matrix = rcm_files.create(
        ws, title="Dealing", drafted=True, scope={"tables": ["payroll"], "documents": [deal]}
    )["id"]
    scoped = ws.add_rcm({"process": "Deal", "risk": "Unconfirmed deal", "file_id": matrix})
    default = ws.add_rcm({"process": "Deal", "risk": "Unauthorised deal"})

    def read(row):
        scope = adapters.test_generate_scope(ws, row["id"])
        tables = sorted(
            c.metadata["table"]
            for c in scope.candidates[adapters.TEST_GENERATE_TABLE_METADATA_SOURCE_ID]
        )
        evidence = [
            t for c in scope.candidates[adapters.TEST_GENERATE_EVIDENCE_TYPE_SOURCE_ID]
            for t in c.metadata["document_types"]
        ]
        schemas = [
            t for c in scope.candidates[adapters.TEST_GENERATE_SCHEMA_SOURCE_ID]
            for t in c.metadata["document_types"]
        ]
        return tables, sorted(evidence), sorted(schemas)

    assert read(scoped) == (["payroll"], ["treasury_deal_ticket"], ["treasury_deal_ticket"])
    tables, evidence, _schemas = read(default)
    assert tables == ["invoices", "payroll"]
    assert evidence == ["fx_contract", "treasury_deal_ticket"]


def test_a_matrix_is_designed_against_the_schemas_of_what_it_covers(monkeypatch):
    from app import cycle_rulesets, document_schemas

    ws, deal, _confirmation = _scoped_engagement(monkeypatch)
    matrix = rcm_files.create(ws, title="Dealing", drafted=True, scope={"documents": [deal]})["id"]
    before = (cycle_rulesets.schema_basis(ws), cycle_rulesets.schema_basis(ws, matrix))

    # A schema the matrix's documents do not hold moves the engagement's basis
    # and leaves the matrix's standing.
    document_schemas.save_schema(ws, "fx_contract", _CONFIRMATION_FIELDS[:1])
    after = (cycle_rulesets.schema_basis(ws), cycle_rulesets.schema_basis(ws, matrix))
    assert after[0] != before[0] and after[1] == before[1]
    document_schemas.save_schema(ws, "treasury_deal_ticket", _DEAL_FIELDS[:1])
    assert cycle_rulesets.schema_basis(ws, matrix) != before[1]


def test_the_record_answers_for_each_matrix():
    from app import engagement_progress

    ws, matrix, drafted, imported = _engagement()
    empty = rcm_files.create(ws, title="Treasury")

    issues = engagement_progress.rcm_issues(ws, [drafted["id"]])
    assert issues == [
        "Risk and control matrix: 1 RCM row has no test.",
        "Treasury: no risks or controls are recorded yet.",
    ]
    # One matrix, as before: no names.
    lone = workspaces.create_workspace("One matrix")
    row = lone.add_rcm({"process": "Pay", "risk": "Duplicate payments"})
    assert engagement_progress.rcm_issues(lone, [row["id"]]) == ["1 RCM row has no test."]


def test_the_unvouched_cause_is_asked_of_the_matrix_whose_rules_should_vouch():
    from app import cycle_rulesets
    from app.agent.capabilities import tests as test_capabilities

    ws, matrix = _rules_engagement()
    ws.add_rcm(
        {
            "process": "Settle",
            "risk": "Unconfirmed settlement",
            "file_id": matrix,
            "control_attributes": [{
                "key": "confirmed",
                "assertion": "Existence",
                "requirement": "Each settlement is confirmed by the counterparty.",
                "evidence_kind": "transaction_cycle",
            }],
        }
    )
    pending = cycle_rulesets.save(ws, _rules("Settlement"), proposed_by="agent", matrix=matrix)

    assert test_capabilities._unvouching_matrix(ws, ["fx_contract"]) == matrix
    cause, sentence, ruleset_id = test_capabilities._unvouched_cause(ws, ["fx_contract"])
    assert cause == "ruleset_unapproved" and ruleset_id == pending["ruleset_id"]
    assert sentence.startswith("in Settlement, ")
