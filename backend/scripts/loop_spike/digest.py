"""Print a compact, scoreable digest of each spike result.

Usage: LOOP_SPIKE_DIR=<scratch> python digest.py [--table] [REQUEST_ID ...]

``--table`` prints one line per run, so the repeats of a request read side by
side; without it, each run's conversation, children, actions and workspace
diff. A step 0 result (``results/<id>/summary.json``) reads as one run.
"""

import json
import os
import sys
from pathlib import Path

RESULTS = Path(os.environ["LOOP_SPIKE_DIR"]).resolve() / "results"


def runs(rid: str) -> list[tuple[str, Path]]:
    out = RESULTS / rid
    repeats = sorted((path for path in out.iterdir() if path.is_dir() and path.name[:1] == "r"
                      and path.name[1:].isdigit()), key=lambda path: int(path.name[1:]))
    return [(f"{rid} {path.name}", path) for path in repeats] or [(rid, out)]


def row(label: str, out: Path) -> None:
    if (out / "harness_error.txt").exists():
        print(f"{label:10} HARNESS ERROR")
        return
    s = json.loads((out / "summary.json").read_text())
    u = s.get("usage") or {}
    actions = ",".join(f"{a.get('type')}:{a.get('status')}" for a in s.get("actions") or []) or "-"
    children = ",".join(
        "+".join((c.get("route") or {}).get("requested_outcomes") or []) + f":{c.get('status')}"
        for c in s["children"]
    ) or "-"
    asked = sum(1 for entry in s["harness_log"] if "answered_interaction" in entry or "answered_free_text" in entry)
    diff = [line for line in (out / "workspace_diff.txt").read_text().splitlines() if line.strip()]
    print(f"{label:10} {s['status']:10} {s['elapsed_s']:>7}s turns={u.get('llm_turns')} "
          f"prompt={u.get('prompt_tokens')} asked={asked} diff={len(diff)} children={children} actions={actions}")


def digest(rid: str, out: Path) -> None:
    if (out / "harness_error.txt").exists():
        print(f"##### {rid} HARNESS ERROR\n" + (out / "harness_error.txt").read_text()[-1500:])
        return
    s = json.loads((out / "summary.json").read_text())
    u = s.get("usage") or {}
    child_prompt = sum(int((c.get("usage") or {}).get("prompt_tokens") or 0) for c in s["children"])
    child_completion = sum(int((c.get("usage") or {}).get("completion_tokens") or 0) for c in s["children"])
    print(f"##### {rid}  status={s['status']}  {s['elapsed_s']}s  loop_turns={u.get('llm_turns')} "
          f"tool_calls={u.get('tool_calls')} loop_prompt={u.get('prompt_tokens')} "
          f"loop_completion={u.get('completion_tokens')} child_prompt={child_prompt} "
          f"child_completion={child_completion}")
    conv = json.loads((out / "run" / "conversation.json").read_text())["messages"]
    for m in conv:
        if m["role"] == "assistant":
            text = (m.get("content") or "").strip()
            if text:
                print("   SAY:", text[:300].replace("\n", " "))
            for t in m.get("tool_calls") or []:
                args = t["function"]["arguments"]
                print("   CALL", t["function"]["name"], args[:400].replace("\n", " "))
        elif m["role"] == "tool":
            print("     <-", (m.get("content") or "")[:260].replace("\n", " "))
        elif m["role"] == "user" and "turns that only" in (m.get("content") or ""):
            print("   NUDGE: read-only limit")
    for c in s["children"]:
        route = c.get("route") or {}
        print("   CHILD", c["id"], c["status"], c.get("engine"), route.get("requested_outcomes"),
              route.get("target_refs"))
    for a in s.get("actions") or []:
        print("   ACTION", a.get("type"), a.get("status"), str(a.get("error") or "")[:200])
    for entry in s["harness_log"]:
        print("   HARNESS", {k: v for k, v in entry.items() if k != "t"})
    run = json.loads((out / "run" / "run.json").read_text())
    final = run.get("summary") or run.get("final_note") or ""
    msgs = [m for m in run.get("messages") or [] if m.get("role") in ("agent", "assistant")]
    if msgs:
        final = final or msgs[-1].get("content")
    print("   FINAL:", str(final)[:1500].replace("\n", " | "))
    if s.get("error"):
        print("   ERROR:", s["error"][:500])
    if s.get("warnings"):
        print("   WARN:", json.dumps(s["warnings"], default=str)[:500])
    diff = (out / "workspace_diff.txt").read_text().strip()
    print("   DIFF:", (diff[:800] or "(no workspace change)").replace("\n", " | "))
    print()


if __name__ == "__main__":
    table = "--table" in sys.argv
    ids = [arg for arg in sys.argv[1:] if arg != "--table"] or sorted(
        p.name for p in RESULTS.iterdir() if p.is_dir()
    )
    for rid in ids:
        for label, out in runs(rid):
            (row if table else digest)(label, out)
