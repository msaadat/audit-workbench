"""Step 0 spike: drive the steering loop over a disposable copy of a workspace.

Usage: LOOP_SPIKE_DIR=<scratch> python harness.py [REQUEST_ID ...]

Setup, once, in a scratch directory (see docs/steering-loop-spike-2026-12.md):
  sqlite3 Workspaces/workbench.db ".backup '<scratch>/data/workbench.db'"
  cp -a Workspaces/Users/local/Workspaces/procurement <scratch>/pristine/

Each request gets a fresh copy of the pristine workspace, is started exactly as
the chat's take_action hand-off starts it (source=loop, conversation seed), runs
in auto mode, and has any auditor question answered from the request's scripted
answer. The run record, its conversation, its children and a timing summary are
saved under results/<id>/.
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
WORKSPACE = os.environ.get("LOOP_SPIKE_WORKSPACE", "procurement")
DATA = SPIKE / "data"
PRISTINE = SPIKE / "pristine" / WORKSPACE
TARGET = DATA / "Users" / "local" / "Workspaces" / WORKSPACE
RESULTS = SPIKE / "results"
WALL_LIMIT_S = 40 * 60

sys.path.insert(0, str(REPO / "backend"))
from dotenv import load_dotenv  # noqa: E402

load_dotenv(REPO / ".env")
os.environ["WORKBENCH_DATA"] = str(DATA)

import app.agent.runner as runner  # noqa: E402  (import first: circular imports)
from app import auth, workspaces  # noqa: E402
from app.agent import store  # noqa: E402
from app import llm  # noqa: E402


def reset_workspace() -> None:
    TARGET.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["rsync", "-a", "--delete", f"{PRISTINE}/", f"{TARGET}/"], check=True
    )


def open_ws():
    return workspaces.open_workspace(auth.local_principal(), WORKSPACE)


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


def run_one(request: dict) -> dict:
    reset_workspace()
    ws = open_ws()
    out = RESULTS / request["id"]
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
    diff = subprocess.run(
        ["diff", "-rq", "--exclude=AgentRuns", "--exclude=telemetry.db*",
         "--exclude=.status", "--exclude=AssistantChats", str(PRISTINE), str(TARGET)],
        capture_output=True, text=True,
    ).stdout
    (out / "workspace_diff.txt").write_text(diff)
    summary = {
        "id": request["id"],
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


def main(argv: list[str]) -> None:
    requests = json.loads((HERE / "requests.json").read_text())
    wanted = set(argv[1:])
    if len(wanted) != 1:
        # One process per request: resetting the workspace replaces telemetry.db
        # under a SQLite connection the previous run's process still holds.
        for request in requests:
            if wanted and request["id"] not in wanted:
                continue
            subprocess.run([sys.executable, __file__, request["id"]], check=False)
        return
    for request in requests:
        if wanted and request["id"] not in wanted:
            continue
        print(f"== {request['id']}: {request['text']}", flush=True)
        try:
            summary = run_one(request)
            print(f"   -> {summary['status']} in {summary['elapsed_s']}s", flush=True)
        except Exception as error:  # keep going; record it
            import traceback
            (RESULTS / request["id"]).mkdir(parents=True, exist_ok=True)
            (RESULTS / request["id"] / "harness_error.txt").write_text(traceback.format_exc())
            print(f"   !! harness error: {error}", flush=True)


if __name__ == "__main__":
    print("agent model:", json.dumps(llm.model_profile_snapshot(), default=str)[:400], flush=True)
    main(sys.argv)
