"""File model step 1b: one provenance shape, read from the fields artifacts
already carry, and honest about what they do not say."""

from __future__ import annotations

from app import artifact_provenance, findings
from app.agent import action_tools, artifact_index


def test_parents_are_read_from_workflow_parents_and_other_hashes_are_stamps():
    block = artifact_provenance.provenance(
        "rcm",
        {
            "created_by": "agent",
            "agent_run_id": "run-1",
            "workflow_parents": {"planning:apm": "aaa", "planning:cycle": "bbb"},
            "workflow_parent_sha1": "aaa",
            "updated": "2026-12-01T00:00:00+00:00",
        },
        revision="ccc",
    )

    assert block["produced_by"] == {
        "by": "agent", "run_id": "run-1", "from": ["created_by", "agent_run_id"],
    }
    assert block["derived_from"] == {"planning:apm": "aaa", "planning:cycle": "bbb"}
    # Recorded, but not a ref parent_hashes can recompute: kept as a stamp.
    assert block["stamps"] == {"workflow_parent_sha1": "aaa"}
    assert block["revision"] == "sha1:ccc"
    assert block["coverage"] == "parents"


def test_each_kinds_own_producer_field_is_read():
    ruleset = artifact_provenance.provenance("cycle_ruleset", {"proposed_by": "agent"})
    analysis = artifact_provenance.provenance("analysis", {"source": "ai"})
    document = artifact_provenance.provenance("document", {"created_by": "intake", "sha1": "f00"})
    memo = artifact_provenance.provenance("analysis_summary", {"run_id": "20261122-135456-f840b1"})
    person = artifact_provenance.provenance("finding", {"created_by": "user"})

    assert ruleset["produced_by"]["by"] == "agent"
    assert analysis["produced_by"]["by"] == "agent"
    assert document["produced_by"]["by"] == "intake"
    assert document["stamps"] == {"content_sha1": "f00"}
    # A run id with no producer field means a run wrote it.
    assert memo["produced_by"] == {"by": "agent", "run_id": "20261122-135456-f840b1", "from": ["run_id"]}
    assert person["produced_by"]["by"] == "person"
    assert {block["coverage"] for block in (ruleset, analysis, document, memo, person)} == {"producer"}


def test_a_record_that_says_nothing_is_unknown_rather_than_guessed():
    block = artifact_provenance.provenance("observation", {"created": "2026-11-21", "summary": "x"})
    manual = artifact_provenance.provenance("analysis", {"run_id": "manual_20261201"})

    assert block["produced_by"] == {"by": "unknown", "run_id": None, "from": []}
    assert block["derived_from"] == {} and block["stamps"] == {}
    assert block["revision"] is None
    assert block["coverage"] == "none"
    # A manual execution's id says who ran it, not who wrote it.
    assert manual["produced_by"]["by"] == "unknown"


def test_the_result_a_saved_analysis_recorded_is_a_stamp():
    block = artifact_provenance.provenance(
        "analysis", {"created_by": "agent", "last_result": {"result_sha1": "r1", "run_id": "x"}}
    )
    assert block["stamps"] == {"result_sha1": "r1"}


def test_get_artifact_returns_provenance_and_the_listing_stays_compact(workspace_with_data):
    ws = workspace_with_data
    finding = findings.add(ws, {"title": "Late approvals"})
    session = action_tools.ActionToolSession(ws.reload(), [])

    read = session.dispatch("get_artifact", {"ref": f"finding:{finding['id']}"})
    listed = session.dispatch("list_artifacts", {"kinds": ["finding"]})

    entry = artifact_index.by_ref(artifact_index.build(ws.reload()), f"finding:{finding['id']}")
    assert read["provenance"] == entry["provenance"]
    assert read["provenance"]["revision"] == f"sha1:{entry['sha1']}"
    # The listing is what a loop pages through under a character cap.
    assert all("provenance" not in item for item in listed["artifacts"])


def test_coverage_is_counted_by_kind(workspace_with_data):
    ws = workspace_with_data
    findings.add(ws, {"title": "Late approvals"})
    entries = artifact_index.build(ws.reload())["entries"]

    coverage = artifact_provenance.coverage_by_kind(entries)

    assert set(coverage["finding"]) == {"parents", "producer", "none"}
    assert sum(coverage["finding"].values()) == 1
    assert sum(coverage["table"].values()) == len(ws.table_names())


def test_stored_block_edge_cases_and_worker_metadata():
    # A non-numeric schema version is read as absent rather than crashing.
    malformed = artifact_provenance.provenance(
        "finding", {"created_by": "user", "provenance": {"schema": "v1"}}
    )
    assert malformed["source"] == "legacy"
    assert malformed["produced_by"]["by"] == "person"

    # A stamped block whose producer is unknown and has no parents reports coverage 'none'.
    unknown_stamped = artifact_provenance.provenance(
        "planning",
        {"provenance": {"schema": 1, "produced_by": {"by": "unknown"}, "derived_from": {}}},
    )
    assert unknown_stamped["source"] == "stamped"
    assert unknown_stamped["coverage"] == "none"

    # revised_by_run records worker and worker_hash from request.activity.producer.
    from types import SimpleNamespace

    request = SimpleNamespace(
        capability_id="planning.apm_revised",
        unit_id="apm_revision",
        executor_id="planning.apm_revision",
        proposal_hash="sha256:" + "b" * 64,
        activity={"producer": {"worker_id": "planning.apm_revision", "worker_definition_hash": "sha256:w2"}},
    )
    revised = artifact_provenance.revised_by_run(
        {"created_by": "agent", "agent_run_id": "run-0"}, request, run_id="run-1"
    )
    assert revised["edited_by"]["worker"] == "planning.apm_revision"
    assert revised["edited_by"]["worker_hash"] == "sha256:w2"

    # Authoring from nothing does not stamp edited_by.
    created = artifact_provenance.authored_by_person(user_id="u-1")
    assert created["produced_by"] == {"by": "person", "user_id": "u-1"}
    assert "edited_by" not in created
    assert "edited_by" not in artifact_provenance.edited_by_person(None, user_id="u-1")
