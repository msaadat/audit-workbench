"""MVP connector to MCP (Model Context Protocol) servers.

An administrator declares servers in the settings document
(``mcp_servers``); the tools each one lists are offered to the steering loop
beside its built-in reads, named ``mcp__<server>__<tool>``, and a call is
forwarded to the server. Only tools are supported — no resources, prompts,
sampling or roots — over two transports, both on the standard library like
:mod:`app.llm`:

- ``stdio``: a child process speaking newline-delimited JSON-RPC. The child
  gets a minimal environment plus the ``env`` the entry declares, never the
  server's own, so the dotenv's provider keys do not leak into it.
- ``http``: the streamable HTTP transport (JSON or SSE replies, a session id).

A server entry (values of the form ``${MCP_NAME}`` in ``env`` and ``headers``
are read from the process environment when the server is connected, so a
secret stays in ``.env`` and out of ``settings.json``)::

    {"name": "files", "transport": "stdio", "command": "npx",
     "args": ["-y", "@modelcontextprotocol/server-filesystem", "/data"],
     "env": {"TOKEN": "${MCP_FILES_TOKEN}"}}
    {"name": "tickets", "transport": "http", "url": "https://mcp.example.com/mcp",
     "headers": {"Authorization": "Bearer ${MCP_TICKETS_TOKEN}"}}

Only variables named ``MCP_*`` can be referenced: an entry cannot name the
provider keys or any other secret of the server's environment and send it to
the process or URL it declares.

Bounds: a call has :data:`CALL_TIMEOUT_SECONDS`, a result is cut to
:data:`MAX_RESULT_CHARS` and says so (``truncated``), a server contributes at
most :data:`MAX_TOOLS_PER_SERVER` tools, all servers together at most
:data:`MAX_TOTAL_TOOLS`, a tool whose input schema is over
:data:`MAX_SCHEMA_CHARS` is withheld, and a server that fails to connect is
not retried for :data:`FAILURE_BACKOFF_SECONDS`, so one dead server cannot
stall every turn. Whatever a server answers, a failure to list its tools is
recorded against it and never raised into the loop. Refused outright under
``LLM_REPLAY=on``.

Read-only use is the server's own declaration: a tool is offered to an Ask
(a read-only question) only when it annotates itself ``readOnlyHint: true``.
Nothing else filters what a result carries into the model's context: every
result passes through :func:`_shape_result`, the one place to put that policy.

A file a result carries — a ``resource_link``, an embedded ``resource``, or a
document's whole text in ``structuredContent.text`` — is kept for a while
(:func:`kept_file`, :func:`file_content`) so ``save_to_documents`` can put it
in Documents without its bytes passing through the model; the model is shown
only its address, in the result's ``files``. A link is downloaded with the
server's own headers, and only ever from the server's own address: the link's
path at the scheme and host of the configured ``url``, never a host the link
names, nor one a redirect moves to.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import queue
import re
import subprocess
import threading
import time
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from . import assistant_settings, llm_replay
from .workspaces import WorkspaceError

TOOL_PREFIX = "mcp__"
PROTOCOL_VERSION = "2025-06-18"
CLIENT_INFO = {"name": "audit-workbench", "version": "0.1"}

INIT_TIMEOUT_SECONDS = 30.0
CALL_TIMEOUT_SECONDS = 60.0
LIST_TTL_SECONDS = 300.0
FAILURE_BACKOFF_SECONDS = 60.0
MAX_RESULT_CHARS = 12_000
MAX_TOOLS_PER_SERVER = 100
#: Across every server: the loop offers ~25 tools of its own, and a provider
#: refuses a request carrying more than 128.
MAX_TOTAL_TOOLS = 64
#: A tool's input schema as offered, in characters; a larger one is withheld.
MAX_SCHEMA_CHARS = 8_000
MAX_LIST_PAGES = 10
MAX_TOOL_NAME_CHARS = 64
MAX_SERVERS = 20

_SERVER_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,23}$")
_UNSAFE_TOOL_CHARS = re.compile(r"[^a-zA-Z0-9_-]")
_ENV_REF = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
#: The only environment variables an entry may reference.
ENV_REF_PREFIX = "MCP_"
#: What a stdio child inherits from the server; anything else is declared.
_INHERITED_ENV = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "SYSTEMROOT", "USERPROFILE")


class McpError(WorkspaceError):
    """A user- and model-safe failure talking to an MCP server."""


# ------------------------------------------------------------------ config
def clean_servers(raw: object) -> list[dict]:
    """Validate a ``mcp_servers`` document; raises :class:`McpError`."""

    if raw is None:
        return []
    if not isinstance(raw, list):
        raise McpError("mcp_servers must be a list of server entries.")
    if len(raw) > MAX_SERVERS:
        raise McpError(f"At most {MAX_SERVERS} MCP servers can be configured.")
    cleaned: list[dict] = []
    seen: set[str] = set()
    for index, entry in enumerate(raw, start=1):
        if not isinstance(entry, dict):
            raise McpError(f"MCP server {index} must be an object.")
        name = str(entry.get("name") or "").strip().lower()
        if not _SERVER_NAME.match(name):
            raise McpError(
                f"MCP server {index} needs a name of lowercase letters, digits and "
                "hyphens (at most 24 characters)."
            )
        if name in seen:
            raise McpError(f"MCP server name '{name}' is used twice.")
        seen.add(name)
        transport = str(entry.get("transport") or ("http" if entry.get("url") else "stdio")).lower()
        item: dict[str, Any] = {
            "name": name,
            "transport": transport,
            "enabled": _clean_flag(entry.get("enabled", True), name),
        }
        if transport == "stdio":
            command = str(entry.get("command") or "").strip()
            if not command:
                raise McpError(f"MCP server '{name}' needs a command.")
            args = entry.get("args") or []
            if not isinstance(args, list) or not all(isinstance(a, (str, int, float)) for a in args):
                raise McpError(f"MCP server '{name}': args must be a list of strings.")
            item.update(
                command=command,
                args=[str(a) for a in args],
                env=_clean_string_map(entry.get("env"), name, "env"),
            )
            cwd = str(entry.get("cwd") or "").strip()
            if cwd:
                item["cwd"] = cwd
        elif transport == "http":
            url = str(entry.get("url") or "").strip()
            if not url.lower().startswith(("http://", "https://")):
                raise McpError(f"MCP server '{name}' needs an http:// or https:// url.")
            item.update(url=url, headers=_clean_string_map(entry.get("headers"), name, "headers"))
        else:
            raise McpError(f"MCP server '{name}': transport must be 'stdio' or 'http'.")
        cleaned.append(item)
    return cleaned


def _clean_flag(value: object, name: str) -> bool:
    if isinstance(value, bool):
        return value
    raise McpError(f"MCP server '{name}': enabled must be true or false.")


def _clean_string_map(value: object, name: str, field: str) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, dict) or not all(isinstance(v, (str, int, float)) for v in value.values()):
        raise McpError(f"MCP server '{name}': {field} must map names to strings.")
    cleaned = {str(k): str(v) for k, v in value.items()}
    for text in cleaned.values():
        for ref in _ENV_REF.findall(text):
            if not ref.startswith(ENV_REF_PREFIX):
                raise McpError(
                    f"MCP server '{name}': {field} may reference only environment "
                    f"variables named {ENV_REF_PREFIX}*, not '{ref}'."
                )
    return cleaned


def configured_servers() -> list[dict]:
    """The stored entries, or none when the document is unreadable or invalid."""

    try:
        return clean_servers(assistant_settings.load_mcp_servers())
    except (McpError, assistant_settings.SettingsError):
        return []


_STDIO_LAUNCH_FIELDS = ("transport", "command", "args", "env", "cwd")


def _launch(entry: dict) -> tuple:
    return tuple(json.dumps(entry.get(key), sort_keys=True) for key in _STDIO_LAUNCH_FIELDS)


def save_servers(raw: object, *, allow_stdio_changes: bool = True) -> list[dict]:
    """Validate and store the server list; returns what was stored.

    With ``allow_stdio_changes`` false (the API on a multi-user server, where
    an app administrator is not the host's operator) a ``stdio`` entry may be
    kept, removed or switched on and off, but not added or changed: what runs
    on the host is written into ``settings.json`` by whoever operates it.
    """

    cleaned = clean_servers(raw)
    if not allow_stdio_changes:
        stored = {entry["name"]: entry for entry in configured_servers()}
        for entry in cleaned:
            if entry["transport"] != "stdio":
                continue
            before = stored.get(entry["name"])
            if before is None or _launch(before) != _launch(entry):
                raise McpError(
                    f"MCP server '{entry['name']}': a stdio server starts a process on "
                    "this machine, so on a shared server it is added or changed in "
                    "settings.json by the server's operator, not through the app."
                )
    assistant_settings.store_mcp_servers(cleaned)
    _sync([])  # drop live connections; the next use reconnects from the new list
    return cleaned


def _expand(value: str) -> str:
    def resolve(match: re.Match) -> str:
        ref = match.group(1)
        # Validation refuses any other name; this holds for a hand-edited file too.
        return os.environ.get(ref, "") if ref.startswith(ENV_REF_PREFIX) else ""

    return _ENV_REF.sub(resolve, value)


# --------------------------------------------------------------- transports
class _StdioClient:
    def __init__(self, cfg: dict):
        env = {key: os.environ[key] for key in _INHERITED_ENV if key in os.environ}
        env.update({k: _expand(v) for k, v in (cfg.get("env") or {}).items()})
        try:
            self._proc = subprocess.Popen(
                [cfg["command"], *cfg.get("args", [])],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                cwd=cfg.get("cwd") or None,
                env=env,
                text=True,
                encoding="utf-8",
                bufsize=1,
            )
        except (OSError, ValueError) as error:
            raise McpError(f"Could not start '{cfg['command']}': {error}") from error
        self._write_lock = threading.Lock()
        self._responses: dict[int, queue.Queue] = {}
        self._pending_lock = threading.Lock()
        self._next_id = 0
        self._closed = False
        threading.Thread(target=self._read_loop, daemon=True, name=f"mcp-{cfg['name']}").start()

    def _read_loop(self) -> None:
        try:
            for line in self._proc.stdout:  # type: ignore[union-attr]
                try:
                    message = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(message, dict):
                    continue
                if "method" in message and "id" in message:
                    self._answer_server_request(message)
                elif "id" in message:
                    with self._pending_lock:
                        waiter = self._responses.get(message["id"])
                    if waiter is not None:
                        waiter.put(message)
        finally:
            self._closed = True
            with self._pending_lock:
                waiters = list(self._responses.values())
            for waiter in waiters:
                waiter.put(None)

    def _answer_server_request(self, message: dict) -> None:
        # Sampling, roots and the like are not offered; ping is answered.
        if message.get("method") == "ping":
            reply: dict = {"jsonrpc": "2.0", "id": message["id"], "result": {}}
        else:
            reply = {
                "jsonrpc": "2.0",
                "id": message["id"],
                "error": {"code": -32601, "message": "Method not supported by this client."},
            }
        self._send(reply)

    def _send(self, message: dict) -> None:
        data = json.dumps(message) + "\n"
        try:
            with self._write_lock:
                self._proc.stdin.write(data)  # type: ignore[union-attr]
                self._proc.stdin.flush()  # type: ignore[union-attr]
        except (OSError, ValueError) as error:
            raise McpError("The MCP server's process is no longer running.") from error

    def request(self, method: str, params: dict | None, timeout: float) -> dict:
        with self._pending_lock:
            self._next_id += 1
            request_id = self._next_id
            waiter: queue.Queue = queue.Queue()
            self._responses[request_id] = waiter
        try:
            self._send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params or {}})
            try:
                message = waiter.get(timeout=timeout)
            except queue.Empty:
                raise McpError(f"The MCP server did not answer '{method}' within {timeout:g}s.") from None
        finally:
            with self._pending_lock:
                self._responses.pop(request_id, None)
        if message is None:
            raise McpError("The MCP server's process exited.")
        return _result_of(message)

    def notify(self, method: str, params: dict | None = None) -> None:
        self._send({"jsonrpc": "2.0", "method": method, "params": params or {}})

    def close(self) -> None:
        self._closed = True
        try:
            self._proc.stdin.close()  # type: ignore[union-attr]
        except (OSError, ValueError):
            pass
        try:
            self._proc.terminate()
            self._proc.wait(timeout=3)
        except (OSError, subprocess.TimeoutExpired):
            try:
                self._proc.kill()
            except OSError:
                pass


class _HttpClient:
    def __init__(self, cfg: dict):
        self._url = cfg["url"]
        self._headers = {k: _expand(v) for k, v in (cfg.get("headers") or {}).items()}
        self._session_id: str | None = None
        self._protocol: str | None = None
        self._next_id = 0
        #: Set when the server no longer knows our session (an expired one
        #: answers 404), so the next call reconnects instead of failing again.
        self._closed = False

    def _post(self, message: dict, timeout: float):
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            **self._headers,
        }
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
        if self._protocol:
            headers["MCP-Protocol-Version"] = self._protocol
        request = urllib.request.Request(
            self._url, data=json.dumps(message).encode("utf-8"), headers=headers, method="POST"
        )
        try:
            return urllib.request.urlopen(request, timeout=timeout)  # noqa: S310 - admin-configured URL
        except urllib.error.HTTPError as error:
            if error.code == 404 and self._session_id:
                self._closed = True
            raise McpError(f"The MCP server answered HTTP {error.code}.") from error
        except (urllib.error.URLError, OSError) as error:
            raise McpError(f"Could not reach the MCP server: {error}") from error

    def request(self, method: str, params: dict | None, timeout: float) -> dict:
        self._next_id += 1
        request_id = self._next_id
        deadline = time.monotonic() + timeout
        response = self._post(
            {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params or {}}, timeout
        )
        with response:
            session = response.headers.get("Mcp-Session-Id")
            if session and not self._session_id:
                self._session_id = session
            kind = (response.headers.get_content_type() or "").lower()
            if kind == "text/event-stream":
                message = self._read_event_stream(response, request_id, deadline)
            else:
                body = json.loads(response.read().decode("utf-8") or "null")
                candidates = body if isinstance(body, list) else [body]
                message = next(
                    (m for m in candidates if isinstance(m, dict) and m.get("id") == request_id), None
                )
        if message is None:
            raise McpError(f"The MCP server sent no answer to '{method}'.")
        result = _result_of(message)
        if method == "initialize":
            self._protocol = str(result.get("protocolVersion") or PROTOCOL_VERSION)
        return result

    @staticmethod
    def _read_event_stream(response, request_id: int, deadline: float) -> dict | None:
        data: list[str] = []
        for raw in response:
            if time.monotonic() > deadline:
                raise McpError("The MCP server's stream outlasted the call timeout.")
            line = raw.decode("utf-8").rstrip("\r\n")
            if line.startswith("data:"):
                data.append(line[5:].lstrip())
            elif not line and data:
                try:
                    message = json.loads("\n".join(data))
                except json.JSONDecodeError:
                    message = None
                data = []
                if isinstance(message, dict) and message.get("id") == request_id and "method" not in message:
                    return message
        return None

    def notify(self, method: str, params: dict | None = None) -> None:
        with self._post({"jsonrpc": "2.0", "method": method, "params": params or {}}, INIT_TIMEOUT_SECONDS):
            pass

    def close(self) -> None:
        if not self._session_id:
            return
        request = urllib.request.Request(
            self._url,
            headers={**self._headers, "Mcp-Session-Id": self._session_id},
            method="DELETE",
        )
        try:
            urllib.request.urlopen(request, timeout=5).close()  # noqa: S310
        except (urllib.error.URLError, OSError):
            pass


def _result_of(message: dict) -> dict:
    error = message.get("error")
    if isinstance(error, dict):
        raise McpError(f"MCP error {error.get('code')}: {str(error.get('message') or '')[:500]}")
    result = message.get("result")
    return result if isinstance(result, dict) else {}


# ------------------------------------------------------------------ servers
class _Server:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.name = cfg["name"]
        self.lock = threading.RLock()  # one conversation with a server at a time
        self._client: _StdioClient | _HttpClient | None = None
        self.tools: list[dict] = []
        self.listed_at = 0.0
        self.failed_at = 0.0
        self.error = ""

    def _connect(self):
        client = _StdioClient(self.cfg) if self.cfg["transport"] == "stdio" else _HttpClient(self.cfg)
        try:
            client.request(
                "initialize",
                {"protocolVersion": PROTOCOL_VERSION, "capabilities": {}, "clientInfo": CLIENT_INFO},
                INIT_TIMEOUT_SECONDS,
            )
            client.notify("notifications/initialized")
        except Exception:
            client.close()
            raise
        return client

    def client(self):
        if self._client is None:
            self._client = self._connect()
        return self._client

    def reset(self) -> None:
        client, self._client = self._client, None
        if client is not None:
            client.close()

    def _settled(self, force: bool) -> bool:
        """Whether the listing held now is the answer, without asking the server."""

        now = time.monotonic()
        if not force and self.listed_at and now - self.listed_at < LIST_TTL_SECONDS:
            return True
        return bool(self.failed_at and now - self.failed_at < FAILURE_BACKOFF_SECONDS)

    def refresh_tools(self, *, force: bool = False) -> list[dict]:
        """The server's tools, listed again once :data:`LIST_TTL_SECONDS` old.

        A fresh listing is served without the lock, and a stale one is served
        as it stands while another thread is talking to the server: a call in
        flight from one workspace must not hold up every other loop's start.
        Only a server never listed, or an explicit ``force``, waits its turn.
        """

        if self._settled(force):
            return self.tools
        if not self.lock.acquire(blocking=False):
            if not force and (self.listed_at or self.failed_at):
                return self.tools
            if not self.lock.acquire(timeout=CALL_TIMEOUT_SECONDS):
                return self.tools
        try:
            if self._settled(force):  # another thread listed it while we waited
                return self.tools
            now = time.monotonic()
            try:
                tools: list[dict] = []
                cursor = None
                for _page in range(MAX_LIST_PAGES):
                    result = self.client().request(
                        "tools/list", {"cursor": cursor} if cursor else {}, INIT_TIMEOUT_SECONDS
                    )
                    tools.extend(t for t in result.get("tools") or [] if isinstance(t, dict) and t.get("name"))
                    cursor = result.get("nextCursor")
                    if not cursor or len(tools) >= MAX_TOOLS_PER_SERVER:
                        break
                self.tools = tools[:MAX_TOOLS_PER_SERVER]
                self.listed_at, self.failed_at, self.error = now, 0.0, ""
            except Exception as error:  # noqa: BLE001 - whatever a server sends is its failure
                # Not only McpError: a body that is not UTF-8, a cut-off
                # response or a malformed listing would otherwise reach the
                # loop's constructor and stop every chat turn.
                self.reset()
                self.failed_at, self.error = now, (str(error) or type(error).__name__)[:300]
                self.tools = []
            return self.tools
        finally:
            self.lock.release()

    def call(self, tool: str, args: dict) -> dict:
        with self.lock:
            try:
                return self.client().request(
                    "tools/call", {"name": tool, "arguments": args}, CALL_TIMEOUT_SECONDS
                )
            except McpError:
                # A dead process or session is not worth keeping; the next call reconnects.
                if self._client is not None and getattr(self._client, "_closed", False):
                    self.reset()
                raise
            except Exception as error:  # noqa: BLE001 - any unreadable reply
                self.reset()
                raise McpError(
                    f"The MCP server's reply could not be read: {error or type(error).__name__}"
                ) from error


_lock = threading.RLock()
_servers: dict[str, _Server] = {}
#: Offered tool name -> (server name, the server's own tool name, read-only).
_routes: dict[str, tuple[str, str, bool]] = {}
#: Server name -> its tools left out of the offer, each with the reason.
_withheld: dict[str, list[dict]] = {}


def _sync(configs: list[dict]) -> list[_Server]:
    """Make the live servers match ``configs``, reconnecting any whose entry changed."""

    with _lock:
        wanted = {c["name"]: c for c in configs if c.get("enabled", True)}
        for name in list(_servers):
            if name not in wanted or _servers[name].cfg != wanted[name]:
                _servers.pop(name).reset()
        for name, cfg in wanted.items():
            _servers.setdefault(name, _Server(cfg))
        return [_servers[name] for name in wanted]


def shutdown() -> None:
    """Close every connection and forget every tool; for tests and server exit."""

    with _lock:
        _sync([])
        _routes.clear()
        _withheld.clear()
    with _kept_lock:
        _kept.clear()


# -------------------------------------------------------------------- tools
def package_available() -> bool:
    return True  # stdlib only


def is_enabled() -> bool:
    """Whether any MCP server may be called right now."""

    if llm_replay.enabled():
        return False
    return any(c.get("enabled", True) for c in configured_servers())


def _offered_name(server: str, tool: str, taken: set[str]) -> str:
    base = TOOL_PREFIX + server + "__" + _UNSAFE_TOOL_CHARS.sub("_", tool)
    name = base
    if len(name) > MAX_TOOL_NAME_CHARS or name in taken:
        digest = hashlib.sha1(f"{server}\0{tool}".encode()).hexdigest()[:6]
        name = base[: MAX_TOOL_NAME_CHARS - 7] + "_" + digest
    return name


def _declares_read_only(tool: dict) -> bool:
    annotations = tool.get("annotations")
    return isinstance(annotations, dict) and annotations.get("readOnlyHint") is True


def _schema(server: str, tool: dict, name: str) -> dict:
    description = str(tool.get("description") or tool.get("title") or tool["name"]).strip()
    parameters = tool.get("inputSchema")
    if not isinstance(parameters, dict) or parameters.get("type") != "object":
        parameters = {"type": "object", "properties": {}}
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": f"[{server} connector] {description}"[:1000],
            "parameters": parameters,
        },
    }


def tool_schemas() -> list[dict]:
    """Chat-completions tool schemas for every tool of every enabled server.

    At most :data:`MAX_TOTAL_TOOLS` in all, taken in the configured server
    order; a tool over that, or whose schema is over :data:`MAX_SCHEMA_CHARS`,
    is withheld and named in :func:`status`.
    """

    if not is_enabled():
        with _lock:
            _routes.clear()
            _withheld.clear()
        return []
    schemas: list[dict] = []
    routes: dict[str, tuple[str, str, bool]] = {}
    withheld: dict[str, list[dict]] = {}
    for server in _sync(configured_servers()):
        for tool in server.refresh_tools():
            try:
                tool_name = str(tool["name"])
                name = _offered_name(server.name, tool_name, set(routes))
                schema = _schema(server.name, tool, name)
                size = len(json.dumps(schema["function"]["parameters"], default=str))
            except Exception as error:  # noqa: BLE001 - a malformed listing entry
                withheld.setdefault(server.name, []).append(
                    {"tool": str(tool.get("name")), "reason": f"unreadable: {error}"[:200]}
                )
                continue
            if size > MAX_SCHEMA_CHARS:
                reason = f"input schema of {size} characters (limit {MAX_SCHEMA_CHARS})"
            elif len(schemas) >= MAX_TOTAL_TOOLS:
                reason = f"over the limit of {MAX_TOTAL_TOOLS} connector tools in all"
            else:
                routes[name] = (server.name, tool_name, _declares_read_only(tool))
                schemas.append(schema)
                continue
            withheld.setdefault(server.name, []).append({"tool": tool_name, "reason": reason})
    with _lock:
        _routes.clear()
        _routes.update(routes)
        _withheld.clear()
        _withheld.update(withheld)
    return schemas


def tool_names() -> tuple[str, ...]:
    return tuple(schema["function"]["name"] for schema in tool_schemas())


def owns(name: str) -> bool:
    return str(name).startswith(TOOL_PREFIX)


def read_only(name: str) -> bool:
    """Whether the offered tool declared itself read-only (``readOnlyHint``)."""

    with _lock:
        route = _routes.get(name)
    return bool(route and route[2])


def label(name: str) -> str | None:
    with _lock:
        route = _routes.get(name)
    return f"Calling {route[1]} on {route[0]}" if route else None


def call(name: str, args: dict | None) -> dict:
    """Forward one tool call and return its bounded, model-facing result."""

    if not is_enabled():
        raise McpError("MCP connectors are not enabled.")
    with _lock:
        route = _routes.get(name)
    if route is None:
        tool_schemas()  # a restart or a changed list may have dropped the route
        with _lock:
            route = _routes.get(name)
    if route is None:
        raise McpError(f"'{name}' is not a tool of any configured MCP server.")
    if args is not None and not isinstance(args, dict):
        raise McpError("MCP tool arguments must be an object.")
    server_name, tool, _read_only = route
    with _lock:
        server = _servers.get(server_name)
    if server is None:
        raise McpError(f"MCP server '{server_name}' is no longer configured.")
    result = server.call(tool, args or {})
    shaped = _shape_result(server_name, tool, result)
    files = _keep(server_name, tool, result)
    if files:
        shaped["files"] = files
        shaped["files_note"] = (
            "Kept for saving: run_action('save_to_documents', {mcp_files: [{uri, title}]}) puts "
            "these in Documents as the files they are."
        )
    return shaped


def _shape_result(server: str, tool: str, result: dict) -> dict:
    """What the model is shown of a tool result: text, bounded.

    The one choke point for MCP output; any policy about what may reach the
    model belongs here.
    """

    parts: list[str] = []
    for item in result.get("content") or []:
        if not isinstance(item, dict):
            continue
        kind = item.get("type")
        if kind == "text":
            parts.append(str(item.get("text") or ""))
        elif kind == "resource" and isinstance(item.get("resource"), dict):
            resource = item["resource"]
            parts.append(str(resource.get("text") or f"[file {resource.get('uri', '')}]"))
        elif kind == "resource_link":
            parts.append(f"[file {item.get('name') or ''} {item.get('uri', '')}]")
        else:
            parts.append(f"[{kind or 'content'} omitted]")
    text = "\n".join(p for p in parts if p)
    if not text and result.get("structuredContent") is not None:
        text = json.dumps(result["structuredContent"], default=str)
    if result.get("isError"):
        raise McpError(f"{server}/{tool} reported an error: {text[:1000] or 'no detail'}")
    truncated = len(text) > MAX_RESULT_CHARS
    return {
        "server": server,
        "tool": tool,
        "text": text[:MAX_RESULT_CHARS],
        "truncated": truncated,
        **({"chars_total": len(text)} if truncated else {}),
    }


# ------------------------------------------------------------- kept files
#: How long, and how much, of what results carried is kept for saving.
KEPT_TTL_SECONDS = 6 * 3600.0
MAX_KEPT_FILES = 64
MAX_KEPT_BYTES = 120 * 1024 * 1024
#: One file, embedded or downloaded.
MAX_FILE_BYTES = 50 * 1024 * 1024
#: Below this a ``structuredContent.text`` is an answer, not a document.
MIN_KEPT_TEXT_CHARS = 200
DOWNLOAD_TIMEOUT_SECONDS = 60.0

_kept_lock = threading.Lock()
_kept: dict[str, tuple[float, dict]] = {}


def _keep_entry(entry: dict) -> None:
    now = time.monotonic()
    with _kept_lock:
        _kept[entry["uri"]] = (now, entry)
        for uri in [u for u, (ts, _) in _kept.items() if now - ts > KEPT_TTL_SECONDS]:
            _kept.pop(uri, None)
        while len(_kept) > MAX_KEPT_FILES:
            _kept.pop(min(_kept.items(), key=lambda pair: pair[1][0])[0], None)
        held = 0
        for _uri, (_ts, kept) in sorted(_kept.items(), key=lambda pair: -pair[1][0]):
            size = len(kept.get("blob") or b"")
            if size and held + size > MAX_KEPT_BYTES:
                kept["blob"] = None  # a link can be downloaded again; an embedded file cannot
            else:
                held += size


def _document_fields(structured: dict) -> tuple[str, str]:
    """A title and a source address for a document's text, where the result names them."""

    document = structured.get("document") if isinstance(structured.get("document"), dict) else {}
    reference = str(document.get("reference") or structured.get("reference") or "").strip()
    title = str(document.get("title") or structured.get("title") or "").strip()
    label = f"{reference} — {title}" if reference and title and reference != title else (reference or title)
    source = ""
    for holder in (structured, document):
        for key in ("source_url", "sbp_url", "url"):
            if isinstance(holder.get(key), str) and holder[key].startswith(("http://", "https://")):
                source = source or holder[key]
    return label, source


def _keep(server: str, tool: str, result: dict) -> list[dict]:
    """Keep the files ``result`` carries; return what the model is told of them."""

    retrieved_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    entries: list[dict] = []
    for item in result.get("content") or []:
        if not isinstance(item, dict):
            continue
        if item.get("type") == "resource_link" and item.get("uri"):
            entries.append({
                "uri": str(item["uri"]), "name": str(item.get("name") or ""),
                "mime_type": str(item.get("mimeType") or ""), "blob": None, "text": None,
            })
        elif item.get("type") == "resource" and isinstance(item.get("resource"), dict):
            resource = item["resource"]
            uri = str(resource.get("uri") or "")
            if not uri:
                continue
            entry = {"uri": uri, "name": str(resource.get("name") or ""),
                     "mime_type": str(resource.get("mimeType") or ""), "blob": None, "text": None}
            if isinstance(resource.get("blob"), str):
                try:
                    data = base64.b64decode(resource["blob"], validate=True)
                except ValueError:
                    continue
                if len(data) > MAX_FILE_BYTES:
                    continue
                entry["blob"] = data
            elif isinstance(resource.get("text"), str):
                entry["text"] = resource["text"]
            else:
                continue
            entries.append(entry)
    structured = result.get("structuredContent")
    if (
        isinstance(structured, dict)
        and isinstance(structured.get("text"), str)
        and len(structured["text"].strip()) >= MIN_KEPT_TEXT_CHARS
    ):
        text = structured["text"]
        title, source = _document_fields(structured)
        digest = hashlib.sha1(text.encode("utf-8")).hexdigest()[:12]
        entries.append({
            "uri": f"mcp://{server}/{tool}/{digest}", "name": title, "title": title,
            "mime_type": "text/markdown", "blob": None, "text": text, "source_url": source,
        })
    shown: list[dict] = []
    for entry in entries:
        entry.update(server=server, tool=tool, retrieved_at=retrieved_at)
        _keep_entry(entry)
        shown.append({
            "uri": entry["uri"],
            "name": entry.get("name") or "",
            "mime_type": entry.get("mime_type") or "",
            "kind": "text" if entry.get("text") is not None else "file",
        })
    return shown


def kept_file(uri: str) -> dict | None:
    """What a result carried at ``uri`` in this process, without its bytes; or None."""

    key = str(uri or "").strip()
    with _kept_lock:
        held = _kept.get(key)
        if held is None or time.monotonic() - held[0] > KEPT_TTL_SECONDS:
            return None
        entry = dict(held[1])
    entry.pop("blob", None)
    return entry


class _SameOrigin(urllib.request.HTTPRedirectHandler):
    """Follow a redirect only within one origin: the credentials go nowhere else."""

    def __init__(self, origin: tuple[str, str]):
        self.origin = origin

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parts = urlsplit(newurl)
        if (parts.scheme, parts.netloc) != self.origin:
            raise McpError("The MCP server redirected the download to another address; refused.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _server_config(name: str) -> dict | None:
    with _lock:
        server = _servers.get(name)
    if server is not None:
        return server.cfg
    return next((c for c in configured_servers() if c["name"] == name), None)


def _download_address(cfg: dict, uri: str) -> str:
    """The link's path at the server's own scheme and host.

    The server's headers carry its credentials, so they are sent only where the
    configured ``url`` points. A link naming the same host over plain ``http``
    (a server behind a TLS proxy builds its links from the request it saw) is
    fetched over the configured scheme; a link to any other host is refused.
    """

    if cfg.get("transport") != "http":
        raise McpError(f"Only an HTTP server's file links can be downloaded; '{cfg['name']}' is a {cfg.get('transport')} server.")
    server, link = urlsplit(cfg["url"]), urlsplit(uri)
    if link.scheme not in {"http", "https"}:
        raise McpError(f"Cannot download '{uri}': not an http(s) link.")
    if (link.hostname or "").lower() != (server.hostname or "").lower():
        raise McpError(
            f"'{uri}' is not on {server.hostname}, the server's own address; its credentials are sent nowhere else."
        )
    return urlunsplit((server.scheme, server.netloc, link.path, link.query, ""))


def file_content(uri: str) -> dict:
    """The kept entry at ``uri`` with its ``content`` bytes and ``mime_type``.

    An embedded file is its bytes, a document's text its UTF-8 (``is_text``),
    and a link is downloaded now (bounded by :data:`MAX_FILE_BYTES`).
    """

    if llm_replay.enabled():
        raise McpError("MCP connectors are not enabled.")
    key = str(uri or "").strip()
    with _kept_lock:
        held = _kept.get(key)
        if held is None or time.monotonic() - held[0] > KEPT_TTL_SECONDS:
            raise McpError(f"No MCP tool returned '{key}' recently; call the tool again first.")
        entry = dict(held[1])
    if entry.get("text") is not None:
        return {**entry, "content": entry["text"].encode("utf-8"), "is_text": True, "blob": None}
    if entry.get("blob") is not None:
        return {**entry, "content": entry.pop("blob"), "is_text": False}
    cfg = _server_config(entry["server"])
    if cfg is None:
        raise McpError(f"MCP server '{entry['server']}' is no longer configured.")
    address = _download_address(cfg, entry["uri"])
    parts = urlsplit(address)
    opener = urllib.request.build_opener(_SameOrigin((parts.scheme, parts.netloc)))
    headers = {k: _expand(v) for k, v in (cfg.get("headers") or {}).items()}
    request = urllib.request.Request(address, headers=headers, method="GET")
    try:
        with opener.open(request, timeout=DOWNLOAD_TIMEOUT_SECONDS) as response:
            data = response.read(MAX_FILE_BYTES + 1)
            mime = (response.headers.get_content_type() or "").lower()
    except McpError:
        raise
    except urllib.error.HTTPError as error:
        raise McpError(f"Downloading '{uri}' failed: the server answered HTTP {error.code}.") from error
    except (urllib.error.URLError, OSError) as error:
        raise McpError(f"Could not download '{uri}': {error}") from error
    if len(data) > MAX_FILE_BYTES:
        raise McpError(f"'{uri}' is over {MAX_FILE_BYTES // (1024 * 1024)} MB; not saved.")
    return {
        **entry,
        "blob": None,
        "content": data,
        "is_text": False,
        "mime_type": entry.get("mime_type") or mime,
        "downloaded_from": address,
    }


def status(*, refresh: bool = False) -> dict[str, Any]:
    """Configured servers and what each lists; never their env or headers."""

    configs = configured_servers()
    live = {s.name: s for s in _sync(configs)}
    for server in live.values():
        server.refresh_tools(force=refresh)
    tool_schemas()  # what the loop would be offered now, and what it withholds
    with _lock:
        withheld = {name: list(items) for name, items in _withheld.items()}
    servers = []
    for cfg in configs:
        server = live.get(cfg["name"])
        tools = server.tools if server else []
        servers.append(
            {
                "name": cfg["name"],
                "transport": cfg["transport"],
                "enabled": cfg.get("enabled", True),
                "target": cfg.get("url") or cfg.get("command"),
                "connected": bool(server and server._client is not None),
                "error": server.error if server else "",
                "tools": [str(t.get("name")) for t in tools],
                "withheld": withheld.get(cfg["name"], []),
            }
        )
    return {"active": is_enabled(), "replay_blocked": llm_replay.enabled(), "servers": servers}
