"""The MCP connector: config, both transports, the loop's tool list, dispatch.

A tiny in-test MCP server stands in for a real one: a stdio script (newline
JSON-RPC) and a stateful streamable-HTTP server like sbpeye's (a session id, a
bearer token, JSON or SSE replies).
"""

from __future__ import annotations

import json
import sys
import textwrap
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app import assistant_settings, assistant_tools, mcp_connectors
from app.mcp_connectors import McpError

TOOLS = [
    {
        "name": "search_corpus",
        "description": "Search SBP circulars.",
        "inputSchema": {
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
        },
        "annotations": {"readOnlyHint": True},
    },
    {"name": "echo env", "description": "odd name", "inputSchema": {"type": "object"}},
    {"name": "boom", "description": "always fails", "inputSchema": {"type": "object"}},
    {"name": "big", "description": "a long answer", "inputSchema": {"type": "object"}},
]


def _call_result(name: str, args: dict, env_value: str | None = None) -> dict:
    if name == "search_corpus":
        return {"content": [{"type": "text", "text": f"hits for {args.get('query')}"}]}
    if name == "echo env":
        return {"content": [{"type": "text", "text": env_value or ""}]}
    if name == "boom":
        return {"isError": True, "content": [{"type": "text", "text": "kaput"}]}
    if name == "big":
        return {"content": [{"type": "text", "text": "x" * 50_000}]}
    return {"isError": True, "content": [{"type": "text", "text": "unknown"}]}


STDIO_SERVER = textwrap.dedent(
    """
    import json, os, sys
    TOOLS = json.loads(os.environ["TOOLS_JSON"])
    for line in sys.stdin:
        msg = json.loads(line)
        if "id" not in msg:
            continue
        method = msg["method"]
        if method == "initialize":
            result = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                      "serverInfo": {"name": "fake", "version": "1"}}
        elif method == "tools/list":
            result = {"tools": TOOLS}
        elif method == "tools/call":
            name, args = msg["params"]["name"], msg["params"]["arguments"]
            if name == "search_corpus":
                result = {"content": [{"type": "text", "text": "hits for " + str(args.get("query"))}]}
            elif name == "echo env":
                result = {"content": [{"type": "text", "text": os.environ.get("SECRET_PROBE", "") + "|" + os.environ.get("DECLARED", "")}]}
            elif name == "boom":
                result = {"isError": True, "content": [{"type": "text", "text": "kaput"}]}
            else:
                result = {"content": [{"type": "text", "text": "x" * 50000}]}
        else:
            result = {}
        print(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}), flush=True)
    """
)


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(assistant_settings, "SETTINGS_PATH", tmp_path / "settings.json")
    monkeypatch.delenv("LLM_REPLAY", raising=False)
    mcp_connectors.shutdown()
    yield
    mcp_connectors.shutdown()


def _stdio_entry(tmp_path, **extra) -> dict:
    script = tmp_path / "fake_server.py"
    script.write_text(STDIO_SERVER, encoding="utf-8")
    return {
        "name": "fake",
        "transport": "stdio",
        "command": sys.executable,
        "args": [str(script)],
        "env": {"TOOLS_JSON": json.dumps(TOOLS), "DECLARED": "${MCP_DECLARED_SOURCE}"},
        **extra,
    }


# ------------------------------------------------------------------ config
def test_clean_servers_validates_entries():
    assert mcp_connectors.clean_servers(None) == []
    cleaned = mcp_connectors.clean_servers(
        [{"name": "SBPEye", "url": "https://x.example/mcp", "headers": {"Authorization": "Bearer ${MCP_T}"}}]
    )
    assert cleaned == [
        {
            "name": "sbpeye",
            "transport": "http",
            "enabled": True,
            "url": "https://x.example/mcp",
            "headers": {"Authorization": "Bearer ${MCP_T}"},
        }
    ]
    for bad in (
        [{"name": "a b", "command": "x"}],
        [{"name": "a", "command": "x"}, {"name": "a", "command": "y"}],
        [{"name": "a", "transport": "stdio"}],
        [{"name": "a", "url": "ftp://nope"}],
        [{"name": "a", "command": "x", "args": "not-a-list"}],
        [{"name": "a", "transport": "carrier-pigeon", "command": "x"}],
        [{"name": "a", "command": "x", "env": {"K": "${OPENAI_API_KEY}"}}],
        [{"name": "a", "url": "https://x.example", "headers": {"A": "Bearer ${SESSION_SECRET}"}}],
        {"name": "a"},
    ):
        with pytest.raises(McpError):
            mcp_connectors.clean_servers(bad)


def test_nothing_is_offered_until_a_server_is_configured():
    assert not mcp_connectors.is_enabled()
    assert mcp_connectors.tool_schemas() == []


def test_replay_mode_refuses_live_connectors(tmp_path, monkeypatch):
    mcp_connectors.save_servers([_stdio_entry(tmp_path)])
    assert mcp_connectors.is_enabled()
    monkeypatch.setenv("LLM_REPLAY", "on")
    assert not mcp_connectors.is_enabled()
    assert mcp_connectors.tool_schemas() == []


# ------------------------------------------------------------------- stdio
def test_stdio_server_tools_are_namespaced_and_callable(tmp_path):
    mcp_connectors.save_servers([_stdio_entry(tmp_path)])
    schemas = mcp_connectors.tool_schemas()
    names = [s["function"]["name"] for s in schemas]
    assert names == [
        "mcp__fake__search_corpus",
        "mcp__fake__echo_env",
        "mcp__fake__boom",
        "mcp__fake__big",
    ]
    first = schemas[0]["function"]
    assert first["parameters"]["required"] == ["query"]
    assert first["description"].startswith("[fake connector] Search SBP circulars.")
    assert mcp_connectors.label("mcp__fake__search_corpus") == "Calling search_corpus on fake"

    result = mcp_connectors.call("mcp__fake__search_corpus", {"query": "capital adequacy"})
    assert result == {
        "server": "fake",
        "tool": "search_corpus",
        "text": "hits for capital adequacy",
        "truncated": False,
    }


def test_results_are_bounded_and_server_errors_raise(tmp_path):
    mcp_connectors.save_servers([_stdio_entry(tmp_path)])
    mcp_connectors.tool_schemas()
    big = mcp_connectors.call("mcp__fake__big", {})
    assert len(big["text"]) == mcp_connectors.MAX_RESULT_CHARS
    assert big["truncated"] is True and big["chars_total"] == 50_000
    with pytest.raises(McpError, match="kaput"):
        mcp_connectors.call("mcp__fake__boom", {})
    with pytest.raises(McpError, match="not a tool"):
        mcp_connectors.call("mcp__fake__missing", {})


def test_stdio_child_does_not_inherit_the_servers_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("SECRET_PROBE", "provider-key")
    monkeypatch.setenv("MCP_DECLARED_SOURCE", "from-env-ref")
    mcp_connectors.save_servers([_stdio_entry(tmp_path)])
    mcp_connectors.tool_schemas()
    text = mcp_connectors.call("mcp__fake__echo_env", {})["text"]
    assert text == "|from-env-ref"


def test_a_server_that_cannot_start_is_reported_not_raised(tmp_path):
    mcp_connectors.save_servers(
        [{"name": "dead", "transport": "stdio", "command": str(tmp_path / "no-such-binary")}]
    )
    assert mcp_connectors.tool_schemas() == []
    report = mcp_connectors.status()["servers"][0]
    assert report["name"] == "dead" and "Could not start" in report["error"]
    assert report["tools"] == []


def test_a_server_that_exits_is_reconnected_on_the_next_call(tmp_path):
    mcp_connectors.save_servers([_stdio_entry(tmp_path)])
    mcp_connectors.tool_schemas()
    mcp_connectors.call("mcp__fake__search_corpus", {"query": "a"})
    server = mcp_connectors._servers["fake"]
    server._client._proc.kill()
    server._client._proc.wait()
    with pytest.raises(McpError):
        mcp_connectors.call("mcp__fake__search_corpus", {"query": "b"})
    assert mcp_connectors.call("mcp__fake__search_corpus", {"query": "c"})["text"] == "hits for c"


# -------------------------------------------------------------------- http
class _FakeHttpServer:
    """A stateful streamable-HTTP MCP server needing ``Bearer secret``."""

    def __init__(self, *, sse: bool = False):
        self.sse = sse
        #: Answer ``tools/list`` with bytes that are not UTF-8.
        self.garbled_listing = False
        self.sessions: set[str] = set()
        self.seen_headers: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.seen_headers.append({k.lower(): v for k, v in self.headers.items()})
                if self.headers.get("Authorization") != "Bearer secret":
                    self.send_response(401)
                    self.end_headers()
                    return
                method, request_id = body.get("method"), body.get("id")
                session = self.headers.get("Mcp-Session-Id")
                if method != "initialize" and session not in outer.sessions:
                    self.send_response(404)
                    self.end_headers()
                    return
                if request_id is None:
                    self.send_response(202)
                    self.end_headers()
                    return
                extra = {}
                if method == "initialize":
                    new = f"session-{len(outer.sessions) + 1}"
                    outer.sessions.add(new)
                    extra["Mcp-Session-Id"] = new
                    result = {"protocolVersion": "2025-06-18", "capabilities": {}}
                elif method == "tools/list":
                    if outer.garbled_listing:
                        payload = b"\xff\xfe not json"
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(payload)))
                        self.end_headers()
                        self.wfile.write(payload)
                        return
                    result = {"tools": TOOLS[:1]}
                else:
                    result = _call_result(body["params"]["name"], body["params"]["arguments"])
                message = json.dumps({"jsonrpc": "2.0", "id": request_id, "result": result})
                if outer.sse:
                    payload = (
                        'data: {"jsonrpc":"2.0","method":"notifications/message","params":{}}\n\n'
                        f"data: {message}\n\n"
                    ).encode()
                    kind = "text/event-stream"
                else:
                    payload, kind = message.encode(), "application/json"
                self.send_response(200)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(payload)))
                for key, value in extra.items():
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(payload)

            def do_DELETE(self):
                outer.sessions.discard(self.headers.get("Mcp-Session-Id"))
                self.send_response(200)
                self.end_headers()

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/mcp"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture(params=[False, True], ids=["json", "sse"])
def http_server(request):
    server = _FakeHttpServer(sse=request.param)
    yield server
    server.stop()


def _http_entry(server, **extra) -> dict:
    return {
        "name": "sbpeye",
        "url": server.url,
        "headers": {"Authorization": "Bearer ${MCP_SBPEYE_TEST_TOKEN}"},
        **extra,
    }


def test_http_server_with_bearer_token_and_session(http_server, monkeypatch):
    monkeypatch.setenv("MCP_SBPEYE_TEST_TOKEN", "secret")
    mcp_connectors.save_servers([_http_entry(http_server)])
    schemas = mcp_connectors.tool_schemas()
    assert [s["function"]["name"] for s in schemas] == ["mcp__sbpeye__search_corpus"]
    result = mcp_connectors.call("mcp__sbpeye__search_corpus", {"query": "KYC"})
    assert result["text"] == "hits for KYC"
    # After initialize, every request carries the session and the negotiated version.
    later = http_server.seen_headers[-1]
    assert later["mcp-session-id"] == "session-1"
    assert later["mcp-protocol-version"] == "2025-06-18"


def test_http_wrong_token_is_reported(http_server, monkeypatch):
    monkeypatch.setenv("MCP_SBPEYE_TEST_TOKEN", "wrong")
    mcp_connectors.save_servers([_http_entry(http_server)])
    assert mcp_connectors.tool_schemas() == []
    assert "HTTP 401" in mcp_connectors.status()["servers"][0]["error"]


def test_http_expired_session_reconnects(http_server, monkeypatch):
    monkeypatch.setenv("MCP_SBPEYE_TEST_TOKEN", "secret")
    mcp_connectors.save_servers([_http_entry(http_server)])
    mcp_connectors.tool_schemas()
    assert mcp_connectors.call("mcp__sbpeye__search_corpus", {"query": "a"})["text"] == "hits for a"
    http_server.sessions.clear()  # the server forgot us
    with pytest.raises(McpError, match="404"):
        mcp_connectors.call("mcp__sbpeye__search_corpus", {"query": "b"})
    assert mcp_connectors.call("mcp__sbpeye__search_corpus", {"query": "c"})["text"] == "hits for c"


# ------------------------------------------------------------- the loop's tools
def test_loop_offers_and_dispatches_connector_tools(tmp_path, workspace_with_data):
    mcp_connectors.save_servers([_stdio_entry(tmp_path)])
    offered = {s["function"]["name"] for s in assistant_tools.loop_tool_schemas(chat=True)}
    assert {"get_audit_progress", "mcp__fake__search_corpus"} <= offered

    session = assistant_tools.ReadToolSession(workspace_with_data.reload(), chat=True)
    content, artifact = session.dispatch_result("mcp__fake__search_corpus", {"query": "forex"})
    assert artifact is None and content["text"] == "hits for forex"


def test_loop_offers_no_connector_tools_when_none_configured(workspace_with_data):
    offered = {s["function"]["name"] for s in assistant_tools.loop_tool_schemas(chat=True)}
    assert not any(name.startswith("mcp__") for name in offered)
    session = assistant_tools.ReadToolSession(workspace_with_data.reload())
    with pytest.raises(LookupError):
        session.dispatch_result("mcp__fake__search_corpus", {})


def test_settings_save_keeps_the_server_list(tmp_path):
    mcp_connectors.save_servers([_stdio_entry(tmp_path)])
    assistant_settings.save({"temperature": 0.2})
    assert [s["name"] for s in mcp_connectors.configured_servers()] == ["fake"]
    mcp_connectors.save_servers([])
    assert mcp_connectors.configured_servers() == []


# ------------------------------------------------------------- what is offered
def test_environment_references_reach_only_mcp_variables(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "provider-key")
    monkeypatch.setenv("MCP_TOKEN", "connector-key")
    # A hand-edited settings file is not validated on the way in; the
    # expansion itself still names nothing outside MCP_*.
    assert mcp_connectors._expand("${OPENAI_API_KEY}|${MCP_TOKEN}") == "|connector-key"


def test_the_api_on_a_shared_server_cannot_add_or_change_a_stdio_server(tmp_path):
    entry = _stdio_entry(tmp_path)
    with pytest.raises(McpError, match="settings.json"):
        mcp_connectors.save_servers([entry], allow_stdio_changes=False)

    mcp_connectors.save_servers([entry])  # the operator's own file
    # Kept as it is, switched off, or removed: all allowed.
    mcp_connectors.save_servers([entry], allow_stdio_changes=False)
    mcp_connectors.save_servers([{**entry, "enabled": False}], allow_stdio_changes=False)
    mcp_connectors.save_servers(
        [{"name": "remote", "url": "https://x.example/mcp"}, {**entry, "enabled": False}],
        allow_stdio_changes=False,
    )
    for changed in (
        {**entry, "args": [*entry["args"], "--more"]},
        {**entry, "command": "/bin/sh"},
        {**entry, "env": {**entry["env"], "EXTRA": "1"}},
        {**entry, "cwd": "/"},
        {**entry, "name": "renamed"},
    ):
        with pytest.raises(McpError, match="stdio"):
            mcp_connectors.save_servers([changed], allow_stdio_changes=False)
    mcp_connectors.save_servers([], allow_stdio_changes=False)
    assert mcp_connectors.configured_servers() == []


def test_a_garbled_listing_is_the_servers_failure_not_the_loops(http_server, monkeypatch):
    monkeypatch.setenv("MCP_SBPEYE_TEST_TOKEN", "secret")
    http_server.garbled_listing = True
    mcp_connectors.save_servers([_http_entry(http_server)])
    assert mcp_connectors.tool_schemas() == []
    offered = {s["function"]["name"] for s in assistant_tools.loop_tool_schemas(chat=True)}
    assert "get_audit_progress" in offered
    report = mcp_connectors.status()["servers"][0]
    assert report["error"] and report["tools"] == []


def test_connector_tools_are_capped_in_all_and_by_schema_size(tmp_path, monkeypatch):
    mcp_connectors.save_servers([_stdio_entry(tmp_path)])
    monkeypatch.setattr(mcp_connectors, "MAX_TOTAL_TOOLS", 2)
    monkeypatch.setattr(mcp_connectors, "MAX_SCHEMA_CHARS", 60)
    names = [s["function"]["name"] for s in mcp_connectors.tool_schemas()]
    # search_corpus's schema is over 60 characters; the next two fit the cap.
    assert names == ["mcp__fake__echo_env", "mcp__fake__boom"]
    withheld = mcp_connectors.status()["servers"][0]["withheld"]
    assert [(w["tool"], w["reason"].split()[0]) for w in withheld] == [
        ("search_corpus", "input"),
        ("big", "over"),
    ]
    with pytest.raises(McpError, match="not a tool"):
        mcp_connectors.call("mcp__fake__big", {})


def test_a_call_in_flight_does_not_hold_up_a_stale_listing(tmp_path):
    mcp_connectors.save_servers([_stdio_entry(tmp_path)])
    assert len(mcp_connectors.tool_schemas()) == 4
    server = mcp_connectors._servers["fake"]
    server.listed_at -= mcp_connectors.LIST_TTL_SECONDS + 1  # stale
    held, release = threading.Event(), threading.Event()

    def busy():
        with server.lock:
            held.set()
            release.wait(10)

    worker = threading.Thread(target=busy)
    worker.start()
    held.wait(5)
    try:
        started = time.monotonic()
        assert len(server.refresh_tools()) == 4
        assert time.monotonic() - started < 1
    finally:
        release.set()
        worker.join()


def test_an_ask_is_offered_only_connector_tools_that_declare_themselves_read_only(
    tmp_path, workspace_with_data
):
    from app.agent import agent_loop

    mcp_connectors.save_servers([_stdio_entry(tmp_path)])
    ws = workspace_with_data.reload()

    def offered(context: dict) -> set[str]:
        loop = agent_loop.AgentLoop(ws, {"id": "run_mcp_offer", "context": context}, None)
        return {name for name in loop._offered if name.startswith("mcp__")}

    assert offered({"read_only": True}) == {"mcp__fake__search_corpus"}
    assert offered({}) == {
        "mcp__fake__search_corpus",
        "mcp__fake__echo_env",
        "mcp__fake__boom",
        "mcp__fake__big",
    }
