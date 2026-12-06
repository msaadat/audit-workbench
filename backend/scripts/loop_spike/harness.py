"""The steering-loop spike: drive the loop over disposable copies of workspaces.

Usage:
  LOOP_SPIKE_DIR=<scratch> python setup.py            # once: build the scratch root
  LOOP_SPIKE_DIR=<scratch> python harness.py [--requests requests_6d.json]
      [--repeat 3] [--jobs 3] [REQUEST_ID ...]

Step 0 used ``requests.json`` against ``procurement`` as it stood on
3 December 2026; its ids no longer exist there. Step 6d uses
``requests_6d.json`` over the three engagements ``setup.py`` prepares; the
step 7 evaluation uses ``requests_7.json``, which also needs the skill and
the signed-off file ``setup.py`` seeds into procurement.

Each run gets a fresh copy of its request's pristine workspace (``pristine``,
else ``workspace``), restored into ``Workspaces/<workspace>``; is started
exactly as the chat's take_action hand-off starts it (source=loop,
conversation seed); runs in auto mode; and has any auditor question answered
from the request's scripted answer. The run record, its conversation, its
children and a timing summary are saved under ``results/<id>/r<n>/``.

The model is whatever the environment resolves for the agent profile; set
``AGENT_PROVIDER`` / ``AGENT_MODEL`` to pick another. ``LOOP_SPIKE_FAKE=1``
answers every call from the test suite's scripted model instead (the loop
reads progress and finishes), which checks the plumbing and bills nothing.

``--jobs N`` runs N requests at once, each slot in its own data root
(``data-<slot>/``, seeded from ``data/``), since a run resets its workspace.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
#: Scratch directory holding ``data/`` (a copy of the control-plane database
#: under ``data/workbench.db``), ``pristine/<workspace>/`` and ``results/``.
#: Never point this at the real data root: every request resets the workspace.
SPIKE = Path(os.environ["LOOP_SPIKE_DIR"]).resolve()
#: This process's data root: ``data/``, or a slot's ``data-<n>/`` under --jobs.
DATA = Path(os.environ.get("LOOP_SPIKE_DATA") or SPIKE / "data").resolve()
PRISTINE_ROOT = SPIKE / "pristine"
RESULTS = SPIKE / "results"
WALL_LIMIT_S = 40 * 60
FAKE = os.environ.get("LOOP_SPIKE_FAKE") == "1"

sys.path.insert(0, str(REPO / "backend"))
from dotenv import load_dotenv  # noqa: E402

load_dotenv(REPO / ".env")
os.environ["WORKBENCH_DATA"] = str(DATA)

import app.agent.runner as runner  # noqa: E402  (import first: circular imports)
from app import auth, workspaces  # noqa: E402
from app.agent import store  # noqa: E402
from app import llm  # noqa: E402


def paths(request: dict) -> tuple[Path, Path]:
    workspace = request.get("workspace") or "procurement"
    pristine = PRISTINE_ROOT / (request.get("pristine") or workspace)
    return pristine, DATA / "Users" / "local" / "Workspaces" / workspace


def reset_workspace(request: dict) -> None:
    pristine, target = paths(request)
    target.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["rsync", "-a", "--delete", f"{pristine}/", f"{target}/"], check=True
    )


def open_ws(request: dict):
    return workspaces.open_workspace(auth.local_principal(), request.get("workspace") or "procurement")


def install_fake_model() -> None:
    """Every call answered by the test suite's scripted model: the loop reads
    progress once and finishes. Nothing reaches a provider."""

    sys.path.insert(0, str(REPO / "backend" / "tests"))
    from helpers.fake_llm import FakeAgentLLM

    turns = {"count": 0}

    def loop(_seen: str) -> dict:
        turns["count"] += 1
        name, args = (("get_audit_progress", {}) if turns["count"] == 1
                      else ("finish", {"summary": "Dry run: read progress, changed nothing."}))
        return {"content": "", "tool_calls": [{
            "id": f"call_{name}", "type": "function",
            "function": {"name": name, "arguments": json.dumps(args)},
        }]}

    llm.chat = FakeAgentLLM({"agent:loop": loop})
    llm.agent_status = lambda: {"configured": True, "backend": "fake", "model": "fake"}


#: Interactions already answered. A live run saves its in-memory record over
#: the one a response was written to, so a resolved question can still read as
#: pending on disk; answering it again delivers a stale reply to the next wait.
ANSWERED: set[str] = set()


def answer_pending(ws, run: dict, request: dict, log: list) -> None:
    handle = runner.get_handle(run["id"])
    pending = [
        item for item in run.get("interactions") or []
        if item.get("status") == "pending" and item["id"] not in ANSWERED
    ]
    for interaction in pending:
        ANSWERED.add(interaction["id"])
        runner.resolve_interaction(
            ws, run["id"], interaction["id"], {"text": request["answer"]}
        )
        log.append({"t": time.time(), "answered_interaction": interaction.get("prompt"),
                    "options": interaction.get("options"), "with": request["answer"]})
    question = (run.get("interview") or {}).get("pending_question")
    key = f"{run['id']}:{question}"
    if (
        not pending and question and key not in ANSWERED
        and run.get("status") == "awaiting_input" and handle is not None
    ):
        ANSWERED.add(key)
        with handle.lock:
            handle.inbox.append(request["answer"])
        log.append({"t": time.time(), "answered_free_text": request["answer"]})
    for approval in run.get("approvals") or []:
        if approval.get("status") == "pending" and approval["id"] not in ANSWERED:
            ANSWERED.add(approval["id"])
            decisions = [
                {"item_id": item.get("id"), "decision": "approve"}
                for item in approval.get("items") or []
            ]
            runner.resolve_approval(ws, run["id"], approval["id"], decisions)
            log.append({"t": time.time(), "approved": approval.get("kind"), "items": len(decisions)})


def child_answers(ws, run: dict, request: dict, log: list) -> None:
    for child_id in run.get("children") or []:
        try:
            child = store.load_run(ws, child_id)
        except Exception:
            continue
        if child.get("status") not in store.TERMINAL_STATUSES:
            answer_pending(ws, child, request, log)


def run_one(request: dict, repeat: int) -> dict:
    reset_workspace(request)
    ws = open_ws(request)
    out = RESULTS / request["id"] / f"r{repeat}"
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    command = {"source": store.LOOP_COMMAND_SOURCE, "text": request["text"]}
    context = {"conversation_seed": [{"role": "user", "content": request["text"]}]}
    started = time.time()
    run = runner.start_command_run(ws, "auto", command, context=context)
    run_id = run["id"]
    log: list = []
    status_trace = []
    while True:
        time.sleep(2)
        ws = ws.reload()
        run = store.load_run(ws, run_id)
        if not status_trace or status_trace[-1][1] != run.get("status"):
            status_trace.append((round(time.time() - started, 1), run.get("status")))
            print(f"  [{request['id']}] {status_trace[-1]}", flush=True)
        if run.get("status") in store.TERMINAL_STATUSES:
            break
        answer_pending(ws, run, request, log)
        child_answers(ws, run, request, log)
        if time.time() - started > WALL_LIMIT_S:
            runner.cancel_run(ws, run_id)
            log.append({"t": time.time(), "cancelled": "wall limit"})
            for _ in range(30):
                time.sleep(2)
                run = store.load_run(ws.reload(), run_id)
                if run.get("status") in store.TERMINAL_STATUSES:
                    break
            break
    # Let the thread's finally block settle.
    handle = runner.get_handle(run_id)
    if handle is not None and handle.thread is not None:
        handle.thread.join(timeout=60)
    elapsed = time.time() - started
    ws = ws.reload()
    run_dir = store.run_dir(ws, run_id)
    shutil.copytree(run_dir, out / "run", dirs_exist_ok=True)
    children = []
    for child_id in run.get("children") or []:
        child_dir = store.run_dir(ws, child_id)
        if child_dir.exists():
            shutil.copytree(child_dir, out / "children" / child_id, dirs_exist_ok=True)
        try:
            children.append(store.load_run(ws, child_id))
        except Exception:
            pass
    # A diff of what changed in the workspace, by file.
    pristine, target = paths(request)
    diff = subprocess.run(
        ["diff", "-rq", "--exclude=AgentRuns", "--exclude=telemetry.db*",
         "--exclude=.status", "--exclude=AssistantChats", str(pristine), str(target)],
        capture_output=True, text=True,
    ).stdout
    (out / "workspace_diff.txt").write_text(diff)
    summary = {
        "id": request["id"],
        "repeat": repeat,
        "workspace": request.get("pristine") or request.get("workspace"),
        "kind": request.get("kind"),
        "model": "fake" if FAKE else json.loads(json.dumps(llm.model_profile_snapshot(), default=str)).get("agent"),
        "run_id": run_id,
        "status": run.get("status"),
        "elapsed_s": round(elapsed, 1),
        "status_trace": status_trace,
        "harness_log": log,
        "usage": run.get("usage"),
        "limits": run.get("limits"),
        "children": [
            {"id": c.get("id"), "status": c.get("status"), "engine": c.get("engine"),
             "route": c.get("route"), "usage": c.get("usage")}
            for c in children
        ],
        "actions": run.get("actions"),
        "note": run.get("summary") or run.get("note") or run.get("final_message"),
        "error": run.get("error"),
        "warnings": run.get("warnings"),
        "model_profiles": run.get("model_profiles"),
    }
    (out / "summary.json").write_text(json.dumps(summary, indent=2, default=str))
    return summary


def _slot_data(slot: int) -> Path:
    """A slot's own data root, seeded with the control plane and settings."""

    root = SPIKE / f"data-{slot}"
    (root / "Users" / "local" / "Workspaces").mkdir(parents=True, exist_ok=True)
    for name in ("workbench.db", "settings.json"):
        if (SPIKE / "data" / name).exists() and not (root / name).exists():
            shutil.copy2(SPIKE / "data" / name, root / name)
    return root


def _arguments(argv: list[str]) -> dict:
    options = {"requests": "requests.json", "repeat": 1, "jobs": 1, "ids": [], "one": None}
    items = iter(argv)
    for item in items:
        if item in ("--requests", "--repeat", "--jobs", "--one"):
            value = next(items)
            options[item[2:]] = value if item in ("--requests", "--one") else int(value)
        else:
            options["ids"].append(item)
    return options


def main(argv: list[str]) -> None:
    options = _arguments(argv[1:])
    requests = json.loads((HERE / options["requests"]).read_text())
    if options["one"]:
        # A child process: exactly one run. One process per run, because
        # resetting a workspace replaces telemetry.db under a SQLite
        # connection the previous run's process would still hold.
        request_id, _, repeat = options["one"].partition("#")
        request = next(item for item in requests if item["id"] == request_id)
        if FAKE:
            install_fake_model()
        print(f"== {request_id} r{repeat}: {request['text']}", flush=True)
        try:
            summary = run_one(request, int(repeat))
            print(f"   -> {request_id} r{repeat} {summary['status']} in {summary['elapsed_s']}s", flush=True)
        except Exception as error:  # keep going; record it
            import traceback
            out = RESULTS / request_id / f"r{repeat}"
            out.mkdir(parents=True, exist_ok=True)
            (out / "harness_error.txt").write_text(traceback.format_exc())
            print(f"   !! {request_id} r{repeat} harness error: {error}", flush=True)
        return

    wanted = set(options["ids"])
    jobs = [
        f"{request['id']}#{repeat}"
        for repeat in range(1, options["repeat"] + 1)
        for request in requests
        if not wanted or request["id"] in wanted
    ]
    from concurrent.futures import ThreadPoolExecutor
    from queue import Queue

    slots: Queue = Queue()
    for slot in range(1, options["jobs"] + 1):
        slots.put(slot)

    def launch(job: str) -> None:
        slot = slots.get()
        env = dict(os.environ)
        if options["jobs"] > 1:
            env["LOOP_SPIKE_DATA"] = str(_slot_data(slot))
        try:
            subprocess.run(
                [sys.executable, __file__, "--requests", options["requests"], "--one", job],
                env=env, check=False,
            )
        finally:
            slots.put(slot)

    with ThreadPoolExecutor(max_workers=options["jobs"]) as pool:
        list(pool.map(launch, jobs))


if __name__ == "__main__":
    if "--one" not in sys.argv:
        model = "fake (LOOP_SPIKE_FAKE=1)" if FAKE else json.dumps(llm.model_profile_snapshot(), default=str)[:400]
        print("agent model:", model, flush=True)
    main(sys.argv)
