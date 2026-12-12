"""A driver the agent writes stands on evidence it can show (driver_evidence)."""

from __future__ import annotations

import json

import pytest

from app import documents, web_research
from app.agent import actions
from app.audit_plan import driver_evidence, store as plan_store
from app.workspaces import WorkspaceError

from tests.test_plan_assistant_agent import _seed_plan_workspace

MPS = "https://www.sbp.org.pk/mps-oct-2026.pdf"
PAGE = "The MPC decided to increase the policy rate by 50 bps to 12 percent. Reserves were $14.6 billion."


PDF_URL = "https://www.sbp.org.pk/inflation-monitor-nov-2026.pdf"


def _pdf_bytes() -> bytes:
    import pymupdf

    pdf = pymupdf.open()
    pdf.new_page().insert_text((72, 72), "National CPI inflation was 9.7 percent.")
    return pdf.tobytes()


@pytest.fixture
def fetched(monkeypatch):
    pages = {
        MPS: {"url": MPS, "text": PAGE, "retrieved_at": "2026-12-10T06:00:00+00:00", "pdf": None},
        PDF_URL: {"url": PDF_URL, "text": "National CPI inflation was 9.7 percent.", "retrieved_at": "2026-12-10T06:01:00+00:00", "pdf": _pdf_bytes()},
    }
    monkeypatch.setattr(web_research, "fetched_page", lambda url: dict(pages[url]) if url in pages else None)


def _run(ws, action_type: str, args: dict) -> dict:
    definition = actions.REGISTRY.get(action_type)
    action = {"id": f"act_{action_type}", "type": action_type, "definition_version": 1, "args": args, "target": {}}
    actions.validate_action(action)
    return definition.executor(ws.reload(), action, {"id": "run_evidence", "mode": "auto"})


def _driver(**extra) -> dict:
    return {"year": 2026, "area": "Monetary policy", "risk_factors": "Rate rise", "assessment": "Repricing", **extra}


def test_a_driver_citing_nothing_or_only_its_research_note_is_refused(fetched):
    ws = _seed_plan_workspace("Evidence WS 1")
    with pytest.raises(WorkspaceError, match="must cite the evidence"):
        _run(ws, "add_top_down_driver", _driver())

    note = _run(ws, "save_to_documents", {"title": "Macro brief", "content": "Policy rate 12%."})
    note_id = note["result"]["document_id"]
    assert ws.reload().documents[0]["title"] == "Macro brief"
    with pytest.raises(WorkspaceError, match="must cite the evidence"):
        _run(ws, "add_top_down_driver", _driver(sources=[note_id]))


def test_figures_must_be_found_in_the_fetched_page_they_cite(fetched):
    ws = _seed_plan_workspace("Evidence WS 2")
    cited = {"external_sources": [{"title": "MPS October 2026", "url": MPS}]}

    with pytest.raises(WorkspaceError, match="names no source"):
        _run(ws, "add_top_down_driver", _driver(**cited, indicators=[{"metric": "Policy rate", "current": "12%"}]))
    with pytest.raises(WorkspaceError, match="11.5 not found"):
        _run(ws, "add_top_down_driver", _driver(**cited, indicators=[{"metric": "Policy rate", "prior": "11.5%", "current": "12%", "source": MPS}]))

    added = _run(ws, "add_top_down_driver", _driver(**cited, indicators=[
        {"metric": "Policy rate", "current": "12%", "note": "+50 bps", "source": MPS},
        {"metric": "Reserves", "current": "$14.60B", "source": MPS},
    ]))
    driver = next(d for d in plan_store._load_raw(ws.reload(), 2026)["drivers"] if d["id"] == added["result"]["driver_id"])
    assert driver["indicators"][0]["source"] == MPS


def test_an_unfetched_page_and_the_research_note_are_not_figure_sources(fetched):
    ws = _seed_plan_workspace("Evidence WS 3")
    with pytest.raises(WorkspaceError, match="not fetched"):
        _run(ws, "add_top_down_driver", _driver(external_sources=[{"title": "IMF", "url": "https://www.imf.org/pak"}]))

    note_id = _run(ws, "save_to_documents", {"title": "Brief", "content": "Rate 12%."})["result"]["document_id"]
    with pytest.raises(WorkspaceError, match="cites the research note"):
        _run(ws, "add_top_down_driver", _driver(
            sources=[note_id], external_sources=[{"title": "MPS", "url": MPS}],
            indicators=[{"metric": "Policy rate", "current": "12%", "source": note_id}],
        ))


def test_a_document_stating_the_figure_is_a_source_and_moving_impacts_needs_no_citation(fetched):
    ws = _seed_plan_workspace("Evidence WS 4")
    doc = documents.add_document(ws, "mps.md", b"# MPS\n\nPolicy rate raised to 12 percent.\n")
    _run(ws, "add_top_down_driver", _driver(sources=[doc["id"]], indicators=[{"metric": "Policy rate", "current": "12%", "source": doc["id"]}]))

    # A person's driver with no citations: the agent may still move its units.
    plan_store.add_driver(ws.reload(), 2026, {"area": "Strategy", "risk_factors": "x", "assessment": "y"}, actor="tester")
    person = next(d for d in plan_store._load_raw(ws.reload(), 2026)["drivers"] if d["area"] == "Strategy")
    unit_id = plan_store.get_assessment(ws.reload(), 2026)["units"][0]["id"]
    _run(ws, "update_top_down_driver", {"year": 2026, "driver_id": person["id"], "impacted_units": [{"unit_id": unit_id, "impact": "z"}]})
    with pytest.raises(WorkspaceError, match="must cite the evidence"):
        _run(ws, "update_top_down_driver", {"year": 2026, "driver_id": person["id"], "assessment": "Re-argued"})


def test_numbers_are_compared_as_numbers():
    assert driver_evidence.numbers_in("PKR 280.50 and 1,234 in 2026.") == [280.5, 1234.0, 2026.0]


def test_cited_pages_are_saved_as_documents_once(fetched):
    ws = _seed_plan_workspace("Evidence WS 5")
    cited = [{"title": "MPS October 2026", "url": MPS}, {"title": "Inflation Monitor", "url": PDF_URL}]
    first = _run(ws, "add_top_down_driver", _driver(external_sources=cited, indicators=[
        {"metric": "CPI", "current": "9.7%", "source": PDF_URL},
    ]))
    archived = first["result"]["archived_documents"]
    docs = {d["id"]: d for d in ws.reload().documents}
    assert len(archived) == 2
    assert docs[archived[0]]["title"] == "MPS October 2026" and docs[archived[0]]["file"].endswith(".md")
    assert docs[archived[1]]["file"].endswith(".pdf")
    assert docs[archived[0]]["note"].startswith(f"Fetched from {MPS} on 2026-12-10")
    driver = next(d for d in plan_store._load_raw(ws.reload(), 2026)["drivers"] if d["id"] == first["result"]["driver_id"])
    assert set(archived) <= set(driver["sources"])

    # A second driver citing the same page reuses its document.
    second = _run(ws, "add_top_down_driver", _driver(area="FX", external_sources=cited[:1]))
    assert second["result"]["archived_documents"] == archived[:1]
    assert len(ws.reload().documents) == 2


def test_the_loop_reads_an_uploaded_document_whole():
    from app import markdown_artifacts

    ws = _seed_plan_workspace("Evidence WS 6")
    doc = documents.add_document(ws, "brief.md", b"# Brief\n\nPolicy rate 12 percent.\n")
    read = markdown_artifacts.read(ws.reload(), f"document:{doc['id']}")
    assert "Policy rate 12 percent" in json.dumps(read)
    with pytest.raises(WorkspaceError):
        markdown_artifacts.edit(ws.reload(), f"document:{doc['id']}", "12", "13", expected_sha1=read.get("sha1", ""))


def test_a_plan_research_request_keeps_more_of_its_conversation():
    # FM Audit: at 60k characters the agent fetched 8 pages 32 times.
    from app.agent import agent_loop

    loop = agent_loop.AgentLoop.__new__(agent_loop.AgentLoop)
    loop.run = {"limits": {"max_conversation_chars": agent_loop.PLAN_RESEARCH_CONVERSATION_CHARS}}
    assert loop._conversation_cap == 150_000
    loop.run = {"limits": {}}
    assert loop._conversation_cap == agent_loop.MAX_CONVERSATION_CHARS


def test_an_audit_workspace_saves_fetched_publications_and_a_note(fetched):
    from app import workspaces

    ws = workspaces.create_workspace("Outsourcing evidence")
    receipt = _run(ws, "save_to_documents", {"urls": [{"url": PDF_URL, "title": "Inflation monitor"}, MPS]})
    saved = receipt["result"]["documents"]
    docs = {d["id"]: d for d in ws.reload().documents}
    assert [docs[s["document_id"]]["file"].rsplit(".", 1)[-1] for s in saved] == ["pdf", "md"]
    assert docs[saved[0]["document_id"]]["title"] == "Inflation monitor"
    assert receipt["result_refs"] == [f"document:{s['document_id']}" for s in saved]

    again = _run(ws, "save_to_documents", {"urls": [PDF_URL], "title": "Brief", "content": "CPI 9.7%."})
    assert again["result"]["documents"][0]["document_id"] == saved[0]["document_id"]
    assert len(ws.reload().documents) == 3
    action = {"type": "save_to_documents", "args": {"urls": [PDF_URL], "title": "Brief", "content": "CPI 9.7%."}}
    assert actions.REGISTRY.get("save_to_documents").reconciler(ws.reload(), action) == "committed"


def test_an_unfetched_link_is_refused_and_nothing_is_saved(fetched):
    from app import workspaces

    ws = workspaces.create_workspace("Outsourcing unfetched")
    with pytest.raises(WorkspaceError, match="Only a page fetched"):
        _run(ws, "save_to_documents", {"urls": [PDF_URL, "https://www.sbp.org.pk/C6-Annex-I.pdf"]})
    with pytest.raises(WorkspaceError, match="content to save a note, urls of pages"):
        _run(ws, "save_to_documents", {})
    assert ws.reload().documents == []


def test_a_note_never_writes_over_an_uploaded_document_of_its_name(fetched):
    from app import workspaces

    ws = workspaces.create_workspace("Outsourcing names")
    uploaded = documents.add_document(ws, "brief.md", b"# The client's own brief\n")
    first = _run(ws, "save_to_documents", {"title": "Brief", "content": "Mine.", "filename": "brief"})
    assert first["result"]["source"] == "brief-2.md"
    second = _run(ws, "save_to_documents", {"title": "Brief", "content": "Mine, revised.", "filename": "brief-2"})
    assert second["result"]["document_id"] == first["result"]["document_id"]
    sources = sorted(d["source"] for d in ws.reload().documents)
    assert sources == ["brief-2.md", "brief.md"]
    assert next(d for d in ws.reload().documents if d["id"] == uploaded["id"])["sha1"] == uploaded["sha1"]
