"""Tests for external web research (``ddgs``), SSRF guards, settings toggle,
cross-workspace availability, research-note archival, and driver external citations.
"""

from __future__ import annotations

import json
import socket
import time

import pytest
from fastapi.testclient import TestClient

from app import (
    assistant,
    assistant_settings,
    assistant_tools,
    llm,
    web_research,
    workspaces,
)
from app.agent import actions, runner, store as agent_store
from app.audit_plan import methodology as meth_mod, store as plan_store
from app.main import app


SAMPLE_METHODOLOGY = {
    "name": "Standard Bank Risk Model",
    "groups": [
        {"id": "IR", "name": "Inherent Risk", "aggregation": "sum"},
        {"id": "CR", "name": "Control Risk", "aggregation": "sum"},
    ],
    "factors": [
        {"id": "financial", "group": "IR", "name": "Financial Impact", "scale_min": 1, "scale_max": 10},
        {"id": "control_env", "group": "CR", "name": "Control Environment", "scale_min": 1, "scale_max": 10},
    ],
    "score_formula": "round(IR * 0.8 + CR * 0.2)",
    "rating_rule": "bands",
    "ratings": [
        {"id": "H", "label": "High", "min_score": 7, "cycle_years": 1, "colour": "#DC2626"},
        {"id": "M", "label": "Medium", "min_score": 4, "cycle_years": 3, "colour": "#D97706"},
        {"id": "L", "label": "Low", "min_score": 0, "cycle_years": 5, "colour": "#16A34A"},
    ],
    "override": {"allowed": True, "justification_required": True, "direction": "any"},
    "coverage": {"never_audited": "due", "engagement_rating": "highest", "engagement_due": "any_unit_due"},
    "opinions": ["Satisfactory", "Fair"],
    "plan_line_types": ["Risk-based", "Regulatory"],
    "coverage_scenarios": [],
}


@pytest.fixture(autouse=True)
def _clean_web_cache():
    web_research.clear_cache()
    yield
    web_research.clear_cache()


# --------------------------------------------------------------- SSRF guards
def test_validate_public_url_blocks_private_and_local_targets(monkeypatch):
    for bad in (
        "",
        "ftp://example.com/file",
        "file:///etc/passwd",
        "http://localhost/admin",
        "http://service.internal/secret",
        "http://127.0.0.1:8000/api",
        "http://10.0.0.5/internal",
        "http://169.254.169.254/latest/meta-data/",
        "http://192.168.1.10/",
        "http://[::1]/",
    ):
        with pytest.raises(web_research.WebResearchError):
            web_research.validate_public_url(bad)

    # DNS resolving to a private address is refused
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.1.2.3", port))],
    )
    with pytest.raises(web_research.WebResearchError, match="non-public"):
        web_research.validate_public_url("https://rebind.example.com/report")

    # DNS resolving to a public IP passes
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))],
    )
    assert web_research.validate_public_url("https://www.sbp.org.pk/m_policy/index.asp").startswith("https://")


# -------------------------------------------------------- search & extract
def test_web_search_and_fetch_webpage_with_cache(monkeypatch):
    calls: list[tuple] = []

    class FakeDDGS:
        def __init__(self, timeout=15):
            self.timeout = timeout

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def text(self, query, **kwargs):
            calls.append(("text", query, kwargs))
            return [
                {
                    "title": "SBP Monetary Policy Statement",
                    "href": "https://www.sbp.org.pk/m_policy/2026/mps.htm",
                    "body": "State Bank of Pakistan reduced the policy rate from 17.5% to 12.0%.",
                }
            ]

        def news(self, query, **kwargs):
            calls.append(("news", query, kwargs))
            return [
                {
                    "title": "Pakistan inflation eases in 2026",
                    "url": "https://www.brecorder.com/news/123",
                    "body": "CPI inflation moderated sharply over the past 12 months.",
                    "date": "2026-06-10",
                    "source": "Business Recorder",
                }
            ]

    def fake_get(url, timeout):
        calls.append(("get", url))
        return {"status": 200, "location": "", "content_type": "text/html", "body": b"<html>",
                "markdown": "# SBP Statement\n\n" + ("Policy rate is 12.0%. " * 120)}

    monkeypatch.setattr(web_research, "_make_ddgs", lambda timeout: FakeDDGS(timeout))
    monkeypatch.setattr(web_research, "_http_get", fake_get)
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))],
    )

    res1 = web_research.web_search("Pakistan SBP policy rate 2026", mode="text", timelimit="y")
    assert res1["count"] == 1
    assert res1["results"][0]["url"] == "https://www.sbp.org.pk/m_policy/2026/mps.htm"
    assert not res1.get("cached")

    # Second identical query hits TTL cache
    res2 = web_research.web_search("Pakistan SBP policy rate 2026", mode="text", timelimit="y")
    assert res2.get("cached") is True
    assert len([c for c in calls if c[0] == "text"]) == 1

    # News search works and preserves publisher/date
    news = web_research.web_search("Pakistan CPI inflation", mode="news", timelimit="y")
    assert news["results"][0]["publisher"] == "Business Recorder"
    assert news["results"][0]["published_date"] == "2026-06-10"

    # Webpage text is the page's Markdown, truncated to max_chars
    page = web_research.fetch_webpage("https://www.sbp.org.pk/m_policy/2026/mps.htm", max_chars=1000)
    assert page["truncated"] is True
    assert len(page["content"]) == 1000
    assert page["content"].startswith("# SBP Statement")
    assert ("get", "https://www.sbp.org.pk/m_policy/2026/mps.htm") in calls


def test_fetch_webpage_refuses_a_redirect_to_an_internal_address(monkeypatch):
    def resolve(host, port):
        ip = "10.0.0.7" if host == "intranet.example.com" else "93.184.216.34"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))]

    asked: list[str] = []

    def fake_get(url, timeout):
        asked.append(url)
        if "public" in url:
            return {"status": 302, "location": "http://intranet.example.com/secret", "content_type": "", "body": b"", "markdown": ""}
        return {"status": 200, "location": "", "content_type": "text/html", "body": b"x", "markdown": "secret"}

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr(web_research, "_http_get", fake_get)
    with pytest.raises(web_research.WebResearchError, match="non-public"):
        web_research.fetch_webpage("https://public.example.com/start")
    assert asked == ["https://public.example.com/start"]
    for mapped in ("http://[::ffff:127.0.0.1]/", "http://100.64.0.1/"):
        with pytest.raises(web_research.WebResearchError):
            web_research.validate_public_url(mapped)


def test_fetch_webpage_reads_a_pdf(monkeypatch):
    import pymupdf

    pdf = pymupdf.open()
    pdf.new_page().insert_text((72, 72), "Monetary Policy Statement: policy rate 11%")
    body = pdf.tobytes()
    monkeypatch.setattr(socket, "getaddrinfo", lambda host, port: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))])
    monkeypatch.setattr(web_research, "_http_get", lambda url, timeout: {
        "status": 200, "location": "", "content_type": "application/pdf", "body": body, "markdown": ""})
    page = web_research.fetch_webpage("https://www.sbp.org.pk/mps.pdf")
    assert "policy rate 11%" in page["content"]


# ------------------------------------ settings toggle & both workspace kinds
def test_web_research_enabled_by_default_on_both_workspace_kinds_and_toggleable(monkeypatch):
    # Enabled by default on both audit and audit_plan
    assert web_research.is_enabled() is True
    audit_loop_tools = {s["function"]["name"] for s in assistant_tools.loop_tool_schemas(workspace_kind="audit")}
    plan_loop_tools = {s["function"]["name"] for s in assistant_tools.loop_tool_schemas(workspace_kind="audit_plan")}
    assert {"web_search", "fetch_webpage"} <= audit_loop_tools
    assert {"web_search", "fetch_webpage"} <= plan_loop_tools

    # Toggle off via settings API
    client = TestClient(app)
    resp = client.patch("/api/assistant/settings", json={"web_research_enabled": False})
    assert resp.status_code == 200
    assert resp.json()["web_research_enabled"] is False
    assert resp.json()["web_research_active"] is False

    assert web_research.is_enabled() is False
    assert "web_search" not in {
        s["function"]["name"] for s in assistant_tools.loop_tool_schemas(workspace_kind="audit")
    }
    assert "web_search" not in {
        s["function"]["name"] for s in assistant_tools.loop_tool_schemas(workspace_kind="audit_plan")
    }
    with pytest.raises(web_research.WebResearchError, match="disabled"):
        web_research.web_search("Pakistan GDP")

    # Toggle back on
    resp2 = client.patch("/api/assistant/settings", json={"web_research_enabled": True})
    assert resp2.status_code == 200
    assert resp2.json()["web_research_enabled"] is True
    assert web_research.is_enabled() is True

    # LLM_REPLAY=on blocks live web research
    monkeypatch.setenv("LLM_REPLAY", "on")
    assert web_research.is_enabled() is False
    with pytest.raises(web_research.WebResearchError, match="replay"):
        web_research.web_search("Pakistan GDP")


# ------------------------- end-to-end AgentLoop external research in audit_plan
def test_plan_agent_loop_researches_web_saves_note_and_adds_cited_driver(monkeypatch):
    ws = workspaces.create_workspace("Macro Plan WS", kind="audit_plan")
    meth_mod.save_methodology(ws, SAMPLE_METHODOLOGY, actor="tester")
    plan_store.create_assessment(ws, year=2026, as_of="2025-12-15", actor="tester")
    plan_store.add_unit(
        ws,
        2026,
        {"id": "FM-071", "business_group": "Treasury", "name": "FX Trading", "engagement": "Treasury"},
        actor="tester",
    )
    ws = ws.reload()

    monkeypatch.setattr(
        "app.llm.agent_status",
        lambda: {"configured": True, "provider": "mock", "model": "mock-agent"},
    )
    monkeypatch.setattr(
        web_research,
        "web_search",
        lambda query, **kw: {
            "query": query,
            "mode": kw.get("mode", "text"),
            "retrieved_at": "2026-12-09T12:00:00+00:00",
            "count": 1,
            "results": [
                {
                    "title": "SBP Monetary Policy Statement",
                    "url": "https://www.sbp.org.pk/m_policy/2026/mps.htm",
                    "snippet": "Policy rate eased from 17.5% to 12.0%; FX reserves improved to $11.5B.",
                    "published_date": "2026-11-01",
                    "publisher": "State Bank of Pakistan",
                }
            ],
        },
    )
    # The page the driver's figures are read from, as fetched in this request.
    monkeypatch.setattr(
        web_research,
        "fetched_text",
        lambda url: (
            "The policy rate was reduced from 17.5 percent to 12.0 percent. "
            "Liquid FX reserves rose from $8.2 billion to $11.5 billion."
            if url == "https://www.sbp.org.pk/m_policy/2026/mps.htm" else None
        ),
    )
    monkeypatch.setattr(
        web_research,
        "fetch_webpage",
        lambda url, **kw: {
            "url": url,
            "retrieved_at": "2026-12-09T12:00:05+00:00",
            "total_chars": 120,
            "truncated": False,
            "content": "# SBP Monetary Policy Statement\nPolicy rate reduced from 17.5% to 12.0%. FX reserves rose from $8.2B to $11.5B.",
        },
    )

    saved_doc_id: dict[str, str] = {}
    turn_idx = {"n": 0}

    def fake_chat(messages, tools=None, **kwargs):
        turn_idx["n"] += 1
        n = turn_idx["n"]
        if n == 1:
            return {
                "content": "",
                "tool_calls": [
                    {
                        "id": "c1",
                        "type": "function",
                        "function": {
                            "name": "web_search",
                            "arguments": json.dumps({"query": "Pakistan SBP monetary policy rate forex reserves 2026", "timelimit": "y"}),
                        },
                    }
                ],
                "usage": {"prompt_tokens": 100, "completion_tokens": 30},
                "model": "mock-agent",
                "provider": "mock",
            }
        if n == 2:
            return {
                "content": "",
                "tool_calls": [
                    {
                        "id": "c2",
                        "type": "function",
                        "function": {
                            "name": "fetch_webpage",
                            "arguments": json.dumps({"url": "https://www.sbp.org.pk/m_policy/2026/mps.htm"}),
                        },
                    }
                ],
                "usage": {"prompt_tokens": 120, "completion_tokens": 30},
                "model": "mock-agent",
                "provider": "mock",
            }
        if n == 3:
            return {
                "content": "",
                "tool_calls": [
                    {
                        "id": "c3",
                        "type": "function",
                        "function": {
                            "name": "run_action",
                            "arguments": json.dumps({
                                "action_type": "save_research_note",
                                "args": {
                                    "title": "Pakistan Macroeconomic Landscape 2025-2026",
                                    "content": "SBP cut policy rate from 17.5% to 12.0%. Reserves improved to $11.5B.\n\nSource: https://www.sbp.org.pk/m_policy/2026/mps.htm",
                                },
                            }),
                        },
                    }
                ],
                "usage": {"prompt_tokens": 140, "completion_tokens": 50},
                "model": "mock-agent",
                "provider": "mock",
            }
        if n == 4:
            # Extract document_id from the prior tool message!
            last_tool = next(m for m in reversed(messages) if m.get("role") == "tool")
            payload = json.loads(last_tool["content"])
            doc_id = payload["receipt"]["result"]["document_id"]
            saved_doc_id["id"] = doc_id
            return {
                "content": "",
                "tool_calls": [
                    {
                        "id": "c4",
                        "type": "function",
                        "function": {
                            "name": "run_action",
                            "arguments": json.dumps({
                                "action_type": "add_top_down_driver",
                                "args": {
                                    "year": 2026,
                                    "area": "Pakistan Macroeconomic Environment",
                                    "risk_factors": "Monetary easing (17.5% -> 12.0%) and FX reserve rebuild ($8.2B -> $11.5B).",
                                    "assessment": "Review treasury repricing and FX open-position limits.",
                                    "indicators": [
                                        {"metric": "SBP Policy Rate", "prior": "17.5%", "current": "12.0%", "note": "550 bps easing", "source": "https://www.sbp.org.pk/m_policy/2026/mps.htm"},
                                        {"metric": "SBP FX Reserves", "prior": "$8.2B", "current": "$11.5B", "note": "Improved external buffer", "source": "https://www.sbp.org.pk/m_policy/2026/mps.htm"},
                                    ],
                                    "impacted_units": [{"unit_id": "FM-071", "impact": "Direct FX liquidity and spread impact"}],
                                    "sources": [doc_id],
                                    "external_sources": [
                                        {
                                            "title": "SBP Monetary Policy Statement",
                                            "url": "https://www.sbp.org.pk/m_policy/2026/mps.htm",
                                            "publisher": "State Bank of Pakistan",
                                            "published_date": "2026-11-01",
                                        }
                                    ],
                                },
                            }),
                        },
                    }
                ],
                "usage": {"prompt_tokens": 160, "completion_tokens": 80},
                "model": "mock-agent",
                "provider": "mock",
            }
        return {
            "content": "",
            "tool_calls": [
                {
                    "id": "c5",
                    "type": "function",
                    "function": {
                        "name": "finish",
                        "arguments": json.dumps({
                            "summary": "Researched Pakistan macroeconomic changes, archived the brief, and added the cited top-down driver."
                        }),
                    },
                }
            ],
            "usage": {"prompt_tokens": 140, "completion_tokens": 40},
            "model": "mock-agent",
            "provider": "mock",
        }

    monkeypatch.setattr(llm, "chat", fake_chat)

    run = runner.start_command_run(
        ws,
        mode="permission",
        command={"source": "loop", "text": "Research Pakistan macroeconomic changes and add top-down driver."},
    )
    deadline = time.time() + 10.0
    final = run
    while time.time() < deadline:
        final = agent_store.load_run(ws, run["id"])
        if final.get("status") in agent_store.TERMINAL_STATUSES:
            break
        time.sleep(0.05)

    assert final["status"] == "completed", final.get("error")
    reloaded = ws.reload()
    assert any(d["id"] == saved_doc_id["id"] for d in reloaded.documents)

    assess = plan_store.get_assessment(reloaded, 2026)
    assert len(assess["drivers"]) == 1
    drv = assess["drivers"][0]
    assert drv["area"] == "Pakistan Macroeconomic Environment"
    assert len(drv["indicators"]) == 2
    assert drv["indicators"][0]["metric"] == "SBP Policy Rate"
    assert drv["sources"] == [saved_doc_id["id"]]
    assert len(drv["external_sources"]) == 1
    assert drv["external_sources"][0]["url"] == "https://www.sbp.org.pk/m_policy/2026/mps.htm"


def test_the_loop_trims_repeatable_reads_before_fetched_pages():
    # FM Audit: six calls a turn evicted a fetched policy statement within a
    # turn, so the driver said its figures were "not verified".
    import json

    from app.agent import agent_loop

    def turn(i, names):
        calls = [{"id": f"{i}-{j}", "function": {"name": n, "arguments": "{}"}} for j, n in enumerate(names)]
        return [{"role": "assistant", "content": "", "tool_calls": calls}] + [
            {"role": "tool", "tool_call_id": c["id"], "content": json.dumps({"n": c["function"]["name"], "x": "y" * 5000})}
            for c in calls
        ]

    messages = [{"role": "user", "content": "q"}, *turn(0, ["fetch_webpage", "list_plan_units"])]
    for i in range(1, 6):
        messages += turn(i, ["list_plan_units"] * 3)
    out = agent_loop.bounded_conversation(messages)
    bodies = [m["content"] for m in out if m["role"] == "tool"]
    assert '"n": "fetch_webpage"' in bodies[0]
    assert bodies[1].startswith('{"omitted"')
    assert all('"n": "list_plan_units"' in b for b in bodies[-6:])
