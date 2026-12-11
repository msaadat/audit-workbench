"""Natural-language assistant endpoints.

  GET  /api/assistant/status                        is the LLM configured?
  PATCH /api/assistant/settings                     update provider/model
  GET   /api/assistant/mcp-servers                  configured MCP servers + tools (admin)
  PUT   /api/assistant/mcp-servers                  replace the server list (admin)
  POST /api/workspaces/{id}/run-python              execute an edited snippet

Computations are local and model-facing result previews are bounded.
"""

from __future__ import annotations

from fastapi import APIRouter, Body, Request

from .. import assistant, auth, llm, mcp_connectors, workspaces

WORKSPACE_KIND = "any"
router = APIRouter(prefix="/api", tags=["assistant"])


@router.get("/assistant/status")
def assistant_status():
    """Readable by everyone: the UI has to know whether a model is configured."""
    return llm.status()


@router.patch("/assistant/settings")
# ``request`` follows ``payload`` because FastAPI resolves parameters by
# annotation rather than position, and callers in-process pass the payload
# positionally.
def assistant_settings(payload: dict = Body(...), request: Request = None):
    """Administrator-only: assistant configuration is global.

    Provider credentials, model, sampling, and the vision profile are one
    document shared by everyone on this server, so an ordinary user changing
    them would retarget every other auditor's assistant.
    """
    principal = getattr(request.state, "principal", None)
    if principal is None:
        raise auth.AuthError("This request has no authenticated user.")
    auth.require_admin(principal)
    return llm.update_settings(payload)


def _admin(request: Request | None) -> None:
    principal = getattr(getattr(request, "state", None), "principal", None)
    if principal is None:
        raise auth.AuthError("This request has no authenticated user.")
    auth.require_admin(principal)


@router.get("/assistant/mcp-servers")
def mcp_servers(refresh: bool = False, request: Request = None):
    """Administrator-only: what is configured and which tools each server lists.

    Never returns a server's ``env`` or ``headers``, which may name secrets.
    """
    _admin(request)
    return mcp_connectors.status(refresh=refresh)


@router.put("/assistant/mcp-servers")
def put_mcp_servers(payload: dict = Body(...), request: Request = None):
    """Administrator-only: replace the MCP server list (``{"servers": [...]}``).

    Like the provider settings this is one document shared by everyone on the
    server. A ``stdio`` entry starts a process on this machine, so on a
    multi-user server, where an app administrator is not the host's operator,
    this route may keep, remove or switch one on and off but not add or change
    it: that is done in ``settings.json``.
    """
    _admin(request)
    mcp_connectors.save_servers(
        payload.get("servers"), allow_stdio_changes=auth.single_user_mode()
    )
    return mcp_connectors.status(refresh=True)


@router.post("/workspaces/{workspace_id}/run-python")
def run_python(workspace_id: str, payload: dict = Body(...)):
    """Execute an auditor-reviewed snippet locally.

    ``sandbox.run`` refuses outside single-user mode. The gate lives there
    rather than here because this route is not the only way model-authored
    Python reaches the interpreter — data tests, dashboard tiles, and agent
    analyses all execute through the same function.
    """
    ws = workspaces.load_workspace(workspace_id)
    return assistant.run_python_snippet(ws, payload.get("code", ""))
