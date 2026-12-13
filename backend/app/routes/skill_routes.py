"""Skills and the free files they produce (framework slices S1–S3)."""

from __future__ import annotations

from fastapi import APIRouter, Body, File, Form, HTTPException, UploadFile

from .. import engagement_files, free_files, sign_off, skills, uploads, workspaces
from ..agent import runner
from ..agent.workflows import skills as skills_workflow

WORKSPACE_KIND = workspaces.DEFAULT_WORKSPACE_KIND
router = APIRouter(prefix="/api/workspaces/{workspace_id}", tags=["skills"])


def _ws(workspace_id: str):
    return workspaces.load_workspace(workspace_id, expected_kind=WORKSPACE_KIND)


# ------------------------------------------------------------------ skills
@router.get("/skills")
def list_skills(workspace_id: str):
    return {"items": skills.list_skills(_ws(workspace_id))}


@router.get("/skills/{name}")
def get_skill(workspace_id: str, name: str, scope: str | None = None, version: str | None = None):
    """One skill's files, its acceptance read as a sign-off (S6), and the
    outputs it has filed, newest first — what a person accepts it against."""

    ws = _ws(workspace_id)
    definition = skills.load_skill(ws, name, scope=scope, version=version)
    outputs = [
        {
            "id": item["id"],
            "title": item.get("title"),
            "created": item.get("created"),
            "input_refs": list(item.get("input_refs") or []),
            "version": (item.get("skill") or {}).get("version"),
            "current": (item.get("skill") or {}).get("version") == definition["version"],
            "review": free_files.review_state(item),
        }
        for item in ws.files
        if (item.get("skill") or {}).get("name") == name
    ]
    outputs.sort(key=lambda item: str(item.get("created") or ""), reverse=True)
    return {
        **definition,
        "sign_off": sign_off.of(ws, f"skill:{name}"),
        "outputs": outputs,
    }


@router.post("/skills/{name}/accept")
def accept_skill(workspace_id: str, name: str, payload: dict = Body(default={})):
    """A person accepts a skill as it reads (``version``, 409 if it moved
    since), optionally keeping one of its outputs as its example."""

    ws = _ws(workspace_id)
    skills.accept(
        ws, name,
        version=str(payload.get("version") or "") or None,
        example_file=str(payload.get("example_file") or "") or None,
    )
    return get_skill(workspace_id, name)


@router.put("/skills")
def save_skill(workspace_id: str, payload: dict = Body(...)):
    """Create or update a skill from its files; the name comes from SKILL.md."""

    return skills.save_skill(
        _ws(workspace_id),
        skill_md=str(payload.get("skill_md") or ""),
        schema=payload.get("schema"),
        script=payload.get("script"),
        example=payload.get("example"),
        scope=str(payload.get("scope") or "workspace"),
    )


@router.delete("/skills/{name}")
def delete_skill(workspace_id: str, name: str, scope: str = "workspace"):
    skills.remove_skill(_ws(workspace_id), name, scope=scope)
    return {"deleted": name}


@router.post("/skills/{name}/run")
def run_skill(workspace_id: str, name: str, payload: dict = Body(default={})):
    """Run one skill over the inputs named, as a durable workflow run.

    ``inputs`` are refs (``document:<id>``, ``table:<name>``, or any other
    artifact ref). ``instruction`` is what the auditor wants this time.
    ``force`` asks again even when the same question was answered before.
    """

    ws = _ws(workspace_id)
    skills.load_skill(ws, name)
    inputs = [str(ref) for ref in payload.get("inputs") or [] if str(ref).strip()]
    instruction = str(payload.get("instruction") or "").strip()
    mode = str(payload.get("mode") or "auto")
    try:
        return runner.start_command_run(
            ws,
            mode if mode in {"auto", "permission"} else "auto",
            {
                "source": "tab_button",
                "text": f"Run the {name} skill.",
                "goal_template": "skill_run",
                "requested_outcomes": list(skills_workflow.FULL_SKILL_OUTCOMES),
                "target_refs": [f"skill:{name}", *inputs],
                "generation_mode": "force" if payload.get("force") else "reuse_existing",
            },
            context={"instruction": instruction} if instruction else None,
        )
    except runner.AgentBusyError as error:
        raise HTTPException(409, str(error)) from error


# ------------------------------------------------------------------- files
@router.get("/files")
def list_files(workspace_id: str):
    """Every file of the engagement (framework 4a): the projected ones — the
    memorandum, the matrix, each document — and the native free files, which
    keep the summary fields they always had."""

    ws = _ws(workspace_id)
    native = {item["id"]: free_files.summary(item) for item in ws.files}
    return {
        "items": [
            {**native.get(file["id"], {}), **{k: v for k, v in file.items() if k != "members"}}
            for file in engagement_files.list_files(ws)
        ]
    }


@router.get("/files/tree")
def file_tree(workspace_id: str):
    """The folder view (framework 1g): every file in its kind's folder, each
    bundle one item, with its viewer and the state of its sign-off."""

    return engagement_files.tree(_ws(workspace_id))


@router.post("/files")
def create_file(workspace_id: str, payload: dict = Body(...)):
    """A Markdown file a person writes, in the folder named (its default
    folder when none): a draft until they sign it off."""

    return free_files.create(
        _ws(workspace_id),
        title=str(payload.get("title") or ""),
        folder=payload.get("folder"),
        content=str(payload.get("content") or ""),
    )


@router.post("/files/search")
def search_working_files(workspace_id: str, payload: dict = Body(...)):
    return free_files.search(_ws(workspace_id), str(payload.get("query") or ""))


@router.post("/files/upload")
async def upload_file(
    workspace_id: str,
    file: UploadFile = File(...),
    folder: str = Form(""),
):
    """A Markdown, text or JSON file filed in a folder under Files. Data and
    documents are imported into Inputs instead."""

    data = await uploads.read_upload(file, limit=free_files.MAX_UPLOAD_BYTES)
    return free_files.upload(
        _ws(workspace_id), filename=file.filename or "", data=data, folder=folder or None,
    )


@router.post("/files/folders")
def create_folder(workspace_id: str, payload: dict = Body(...)):
    return {"path": free_files.create_folder(_ws(workspace_id), payload.get("path"))}


@router.patch("/files/folders")
def rename_folder(workspace_id: str, payload: dict = Body(...)):
    """Rename or move a folder a person made, with everything in it."""

    return {"path": free_files.rename_folder(_ws(workspace_id), payload.get("path"), payload.get("to"))}


@router.delete("/files/folders")
def remove_folder(workspace_id: str, path: str):
    """Remove an empty folder a person made."""

    free_files.remove_folder(_ws(workspace_id), path)
    return {"deleted": path}


@router.get("/files/{file_id}")
def get_file(workspace_id: str, file_id: str):
    ws = _ws(workspace_id)
    if engagement_files.is_projected_id(file_id):
        return engagement_files.get_file(ws, file_id)
    record = free_files.get(ws, file_id)
    return {
        **record,
        "mode": "native",
        "sha1": free_files.content_sha1(record),
        "review": free_files.review_state(record),
        # The stored block is the act; what is served is its reading (1e),
        # the same shape every other kind's sign-off is read in.
        "sign_off": sign_off.of(ws, f"file:{file_id}"),
    }


def _native_only(file_id: str) -> None:
    if engagement_files.is_projected_id(file_id):
        raise HTTPException(
            409,
            f"'{file_id}' is presented from its kind's own storage; change it where that kind is edited.",
        )


@router.patch("/files/{file_id}")
def edit_file(workspace_id: str, file_id: str, payload: dict = Body(...)):
    """Rename a file, or — for a Markdown file — replace its text against the
    ``sha1`` of the text the person read."""

    _native_only(file_id)
    ws = _ws(workspace_id)
    if "content" in payload:
        return free_files.revise(
            ws, file_id,
            expected_sha1=str(payload.get("sha1") or ""),
            content=payload.get("content"),
            title=payload.get("title"),
        )
    return free_files.rename(ws, file_id, str(payload.get("title") or ""))


@router.post("/files/{file_id}/move")
def move_file(workspace_id: str, file_id: str, payload: dict = Body(...)):
    """File a free file in another folder under Files. What it says, and so
    its sign-off and what was derived from it, are unchanged."""

    _native_only(file_id)
    return free_files.move(_ws(workspace_id), file_id, payload.get("folder"))


@router.post("/files/{file_id}/sign-off")
def sign_off_file(workspace_id: str, file_id: str, payload: dict = Body(default={})):
    """A person signs the file off as it reads now. With ``sha1``, only if it
    still reads as what they reviewed."""

    _native_only(file_id)
    ws = _ws(workspace_id)
    expected = str((payload or {}).get("sha1") or "")
    if expected and expected != free_files.content_sha1(free_files.get(ws, file_id)):
        raise HTTPException(409, "The file changed since you read it; read it again before signing off.")
    record = free_files.sign_off(ws, file_id)
    return {**record, "review": free_files.review_state(record)}


@router.delete("/files/{file_id}/sign-off")
def withdraw_file_sign_off(workspace_id: str, file_id: str):
    _native_only(file_id)
    record = free_files.withdraw_sign_off(_ws(workspace_id), file_id)
    return {**record, "review": free_files.review_state(record)}


@router.delete("/files/{file_id}")
def delete_file(workspace_id: str, file_id: str):
    _native_only(file_id)
    free_files.remove(_ws(workspace_id), file_id)
    return {"deleted": file_id}
