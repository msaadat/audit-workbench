"""Audit Workbench API — FastAPI app factory.

Serves the JSON API under /api and, when a production build exists at
frontend/dist, the compiled Vue SPA for every other route (history-mode
fallback to index.html). In development the SPA runs on the Vite dev server
instead and proxies /api here.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
import os
from pathlib import Path
import re
import threading

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import accounts, auth, registry
from .auth import AuthError, PermissionError_
from .explore import QueryError
from .llm import LLMError
from .routes.admin_routes import router as admin_router
from .routes.agent_routes import router as agent_router
from .routes.auth_routes import router as auth_router
from .routes.analyses_routes import router as analyses_router
from .routes.analysis_routes import router as analysis_router
from .routes.assistant_routes import router as assistant_router
from .routes.assistant_chat_routes import router as assistant_chat_router
from .routes.engagement_routes import router as engagement_router
from .routes.provenance_routes import router as provenance_router
from .routes.data_test_routes import router as data_test_router
from .routes.debug_routes import router as debug_router
from .routes.document_routes import router as document_router
from .routes.doc_test_routes import router as doc_test_router
from .routes.intake_routes import router as intake_router
from .routes.plan_routes import router as plan_router
from .routes.planning_routes import router as planning_router
from .routes.register_routes import router as register_router
from .routes.sign_off_routes import router as sign_off_router
from .routes.report_routes import router as report_router
from .routes.skill_routes import router as skill_router
from .routes.validation_routes import router as validation_router
from .routes.workspace_routes import router as workspace_router
from .routes.workspace_routes import trash_router as workspace_trash_router
from .assistant_settings import SettingsError
from .document_analysis import AnalysisConflict
from .sandbox import SandboxError
from . import document_types
from .workspaces import (
    WorkspaceConflict,
    WorkspaceError,
    reset_request_revision,
    set_request_revision,
)

FRONTEND_DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"
_WORKSPACE_PATH = re.compile(r"^/api/(?:workspaces|plan)/([^/]+)(?:/|$)")
# Workspace POST endpoints that compute/export/search without mutating any
# engagement artifact or readiness state. Skipping ``stage_status.mark_dirty``
# on these avoids scheduling a background readiness sweep and dropping
# ``projection_cache`` entries on every query-builder click or search.
_READONLY_WORKSPACE_POST = re.compile(
    r"^/api/(?:workspaces|plan)/[^/]+/(?:"
    r"tables/[^/]+/(?:query(?:/export)?|analytics/[^/]+(?:/export)?|validate(?:/(?:detail|export|report))?)"
    r"|analyses/[^/]+/(?:preview|export)"
    r"|(?:documents|files)/search"
    r"|doc-tests/cycle-vouch/candidates"
    r"|doc-tests/prepare-evidence-aware"
    r"|matching/compare"
    r"|report/quality"
    r"|assistant"
    r"|run-python"
    r"|methodology/(?:validate|preview|import/preview)"
    r"|import/preview"
    r"|assessments/[^/]+/methodology-upgrade/preview"
    r")/?$"
)

# A dev server that calls the API directly is a different origin, so it is both
# a CORS origin and an accepted Origin for state-changing requests.  The Vite
# proxy needs no entry here: it forwards the browser's Host, so its requests
# pass as same-origin on any port.  Another localhost port is the same *site*,
# so SameSite=Lax does not cover it and this list stays exact.
DEV_ORIGINS = ["http://localhost:5173", "http://127.0.0.1:5173"]

# Reachable without a session: the login screen has to be able to sign in, ask
# who it is, and accept an invitation.
ANONYMOUS_API_PATHS = ("/api/auth/login", "/api/auth/logout", "/api/auth/me")
ANONYMOUS_API_PREFIXES = ("/api/auth/invite/",)
UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def _is_anonymous_path(path: str) -> bool:
    return path in ANONYMOUS_API_PATHS or path.startswith(ANONYMOUS_API_PREFIXES)


def _origin_is_trusted(request: Request) -> bool:
    """Reject a state-changing request that a different site initiated.

    SameSite=Lax already withholds the session cookie from cross-site POSTs;
    this is the second lock.  A missing ``Origin`` is allowed because non-browser
    clients omit it, and a request with no browser behind it has no ambient
    cookie to abuse in the first place.
    """
    origin = request.headers.get("origin")
    if not origin:
        return True
    if origin in DEV_ORIGINS:
        return True
    host = request.headers.get("host")
    return bool(host) and origin.split("://", 1)[-1] == host


def _expected_revision(request: Request) -> int | None:
    raw = request.headers.get("if-match") or request.headers.get("x-workspace-revision")
    if raw is None:
        return None
    value = raw.strip()
    if value.startswith("W/"):
        value = value[2:]
    value = value.strip('"')
    if value.lower().startswith("rev-"):
        value = value[4:]
    try:
        return int(value)
    except ValueError as error:
        raise WorkspaceError("The workspace revision header must be an integer ETag.") from error


def _prewarm_runtime() -> None:
    """Warm heavy optional ML/document imports in the background on server start.

    CLI scripts, sandbox children, and unit tests avoid paying this at import
    time, while the running API server warms them once so the first workspace
    or chat open does not stall on module imports or ONNX model loading.
    """
    from . import documents, embedding

    for loader in (
        embedding.get_backend,
        documents._load_pymupdf4llm,
        documents._load_markitdown,
    ):
        try:
            loader()
        except Exception:
            pass


def create_app() -> FastAPI:
    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if (
            not os.environ.get("PYTEST_CURRENT_TEST")
            and not os.environ.get("WORKBENCH_DISABLE_PREWARM")
        ):
            threading.Thread(
                target=_prewarm_runtime,
                name="runtime-prewarm",
                daemon=True,
            ).start()
        yield

    app = FastAPI(title="Audit Workbench", lifespan=lifespan)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=DEV_ORIGINS,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["ETag", "X-Workspace-Revision"],
    )

    @app.middleware("http")
    async def workspace_revision_contract(request: Request, call_next):
        """Expose revisions on every workspace response and reject stale writes.

        Existing clients may omit ``If-Match`` during the compatibility window;
        clients that supply it get strict optimistic concurrency semantics.  A
        route still loads its own fresh workspace and every actual save performs
        compare-and-swap under the shared workspace writer lock.
        """
        match = _WORKSPACE_PATH.match(request.url.path)
        if match is None:
            return await call_next(request)
        workspace_id = match.group(1)
        try:
            expected = _expected_revision(request)
        except WorkspaceError as error:
            return JSONResponse({"detail": str(error)}, status_code=400)
        current = None
        try:
            from .workspaces import read_revision

            current = read_revision(workspace_id)
            if request.method in {"POST", "PUT", "PATCH", "DELETE"} and expected is not None:
                if current != expected:
                    conflict = WorkspaceConflict(expected, current)
                    response = JSONResponse(
                        {
                            "detail": str(conflict),
                            "code": "workspace_revision_conflict",
                            "expected_revision": expected,
                            "current_revision": current,
                        },
                        status_code=409,
                    )
                    response.headers["ETag"] = f'"rev-{current}"'
                    response.headers["X-Workspace-Revision"] = str(current)
                    return response
        except WorkspaceError:
            # Let the endpoint and the normal WorkspaceError handler produce
            # the existing not-found response.
            return await call_next(request)
        token = None
        is_mutating = request.method in UNSAFE_METHODS and not (
            request.method == "POST"
            and _READONLY_WORKSPACE_POST.match(request.url.path) is not None
        )
        if request.method in {"POST", "PUT", "PATCH", "DELETE"} and expected is not None:
            token = set_request_revision(expected, workspace_id=workspace_id)
        try:
            response = await call_next(request)
        finally:
            if token is not None:
                reset_request_revision(token)
            if is_mutating and request.url.path.startswith("/api/workspaces/"):
                # Whatever the route wrote, and however it wrote it, the stored
                # stage status no longer answers for it.
                try:
                    from . import stage_status
                    from .workspaces import workspace_root_of

                    stage_status.mark_dirty(workspace_root_of(workspace_id))
                except WorkspaceError:
                    pass
        # Re-read after every request, reads included: a read may write (the
        # plan dashboard files a completed engagement's opinion into audit
        # history), and an ETag from before it would fail the client's next
        # write with a conflict it never caused.
        try:
            from .workspaces import read_revision

            current = read_revision(workspace_id)
        except WorkspaceError:
            pass
        if current is not None:
            response.headers["ETag"] = f'"rev-{current}"'
            response.headers["X-Workspace-Revision"] = str(current)
        return response

    @app.middleware("http")
    async def principal_scope(request: Request, call_next):
        """Establish who this request acts as, for the whole request.

        Declared after the revision middleware so it wraps it: the revision
        contract resolves workspaces itself and must run inside an established
        principal.  In single-user mode this is the local account, so behavior
        is unchanged; Phase 3 replaces the resolution with a session lookup.
        """
        # Brought up here rather than in the factory: ``app = create_app()``
        # runs at import, before a data root is settled.  Both calls are
        # idempotent and memoised, so this costs a set lookup per request.
        registry.ensure_reconciled()
        if not auth.single_user_mode():
            accounts.ensure_env_admin()
        path = request.url.path
        if request.method in UNSAFE_METHODS and not _origin_is_trusted(request):
            return JSONResponse(
                {"detail": "Cross-site request refused."}, status_code=403
            )
        principal = auth.resolve_request_principal(request)
        request.state.principal = principal
        if principal is None and path.startswith("/api/") and not _is_anonymous_path(path):
            # Answered here rather than deep in a route so that every API
            # surface — including the ones that never touch a workspace — is
            # closed by default rather than by remembering to check.
            return JSONResponse(
                {"detail": "Sign in to continue.", "code": "unauthenticated"},
                status_code=401,
            )
        with auth.principal_scope(principal):
            return await call_next(request)

    @app.exception_handler(AuthError)
    async def unauthenticated(request: Request, error: Exception):
        return JSONResponse(
            {"detail": str(error), "code": "unauthenticated"}, status_code=401
        )

    @app.exception_handler(PermissionError_)
    async def forbidden(request: Request, error: Exception):
        return JSONResponse({"detail": str(error)}, status_code=403)

    @app.exception_handler(accounts.AccountError)
    async def account_error(request: Request, error: Exception):
        return JSONResponse({"detail": str(error)}, status_code=400)

    @app.exception_handler(WorkspaceError)
    # A document type that is unknown, malformed, or shadows a listed one is the
    # caller's mistake, not a fault. Registered here rather than made a
    # WorkspaceError so ``document_types`` stays a leaf module the catalog can be
    # read from without pulling in workspace storage.
    @app.exception_handler(document_types.DocumentTypeError)
    @app.exception_handler(QueryError)
    @app.exception_handler(SandboxError)
    @app.exception_handler(SettingsError)
    async def user_error(request: Request, error: Exception):
        if isinstance(error, WorkspaceConflict):
            response = JSONResponse(
                {
                    "detail": str(error),
                    "code": "workspace_revision_conflict",
                    "expected_revision": error.expected_revision,
                    "current_revision": error.current_revision,
                    **(
                        {
                            "parent_ref": error.parent_ref,
                            "expected_parent_sha1": error.expected_sha1,
                            "current_parent_sha1": error.current_sha1,
                        }
                        if hasattr(error, "parent_ref") else {}
                    ),
                },
                status_code=409,
            )
            response.headers["ETag"] = f'"rev-{error.current_revision}"'
            response.headers["X-Workspace-Revision"] = str(error.current_revision)
            return response
        return JSONResponse({"detail": str(error)}, status_code=400)

    @app.exception_handler(LLMError)
    async def llm_error(request: Request, error: Exception):
        # 503: the request was fine, the LLM backend just isn't available.
        return JSONResponse({"detail": str(error)}, status_code=503)

    @app.exception_handler(AnalysisConflict)
    async def analysis_conflict(request: Request, error: Exception):
        return JSONResponse({"detail": str(error)}, status_code=409)

    app.include_router(auth_router)
    app.include_router(admin_router)
    app.include_router(workspace_router)
    app.include_router(workspace_trash_router)
    app.include_router(analysis_router)
    app.include_router(engagement_router)
    app.include_router(provenance_router)
    app.include_router(data_test_router)
    app.include_router(debug_router)
    app.include_router(analyses_router)
    app.include_router(assistant_router)
    app.include_router(assistant_chat_router)
    app.include_router(validation_router)
    app.include_router(skill_router)
    app.include_router(agent_router)
    app.include_router(intake_router)
    app.include_router(plan_router)
    app.include_router(planning_router)
    app.include_router(register_router)
    app.include_router(sign_off_router)
    app.include_router(document_router)
    app.include_router(doc_test_router)
    app.include_router(report_router)

    if FRONTEND_DIST.exists():
        app.mount(
            "/assets",
            StaticFiles(directory=str(FRONTEND_DIST / "assets")),
            name="assets",
        )

        @app.get("/{path:path}", include_in_schema=False)
        async def spa(path: str):
            if path == "api" or path.startswith("api/"):
                # Never answer an unmatched API route with the SPA shell: a 200
                # text/html body is cacheable and leaves the frontend parsing
                # markup as JSON with no error to go on.
                return JSONResponse({"detail": "Not found."}, status_code=404)
            candidate = (FRONTEND_DIST / path).resolve()
            if (
                path
                and candidate.is_file()
                and candidate.is_relative_to(FRONTEND_DIST.resolve())
            ):
                return FileResponse(candidate)
            return FileResponse(FRONTEND_DIST / "index.html")

    return app


app = create_app()
