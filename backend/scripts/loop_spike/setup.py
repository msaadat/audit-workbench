"""Build the spike's scratch root: copies of the engagements, never the originals.

Usage: LOOP_SPIKE_DIR=<scratch> python setup.py

Reads the repository's ``Workspaces/`` and writes only under the scratch root:

  data/workbench.db               a consistent copy of the control plane
  pristine/procurement/           planning done: memorandum and matrix, no tests
  pristine/expenses/              tests written, none run
  pristine/procurement-register/  register-only: procurement with its matrix,
                                  cycle and rules taken out, the SOP's extracted
                                  requirements as a register, and that register
                                  declared the engagement's only criteria

The register-only engagement keeps procurement's identity (it is restored into
``Workspaces/procurement`` for a request that names it), so the registry needs
no second entry. Its register is made from requirements the document analysis
already extracted: no model call.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
SOURCE = REPO / "Workspaces"
SPIKE = Path(os.environ["LOOP_SPIKE_DIR"]).resolve()
DATA = SPIKE / "data"
PRISTINE = SPIKE / "pristine"
COPIED = ("procurement", "expenses")
SOP_TITLE = "procurement_sop_extracts"

if SOURCE.resolve() == DATA.resolve() or SPIKE in SOURCE.resolve().parents or SOURCE.resolve() in SPIKE.parents:
    raise SystemExit("LOOP_SPIKE_DIR must be a scratch directory outside the repository's Workspaces.")

sys.path.insert(0, str(REPO / "backend"))
os.environ["WORKBENCH_DATA"] = str(DATA)


def copy_sources() -> None:
    (DATA / "Users" / "local" / "Workspaces").mkdir(parents=True, exist_ok=True)
    PRISTINE.mkdir(parents=True, exist_ok=True)
    # A consistent copy of a database another process may hold open.
    with sqlite3.connect(SOURCE / "workbench.db") as source, sqlite3.connect(DATA / "workbench.db") as target:
        source.backup(target)
    for name in COPIED:
        destination = PRISTINE / name
        if destination.exists():
            shutil.rmtree(destination)
        shutil.copytree(SOURCE / "Users" / "local" / "Workspaces" / name, destination, symlinks=True)


def restore(pristine: str, workspace: str) -> Path:
    target = DATA / "Users" / "local" / "Workspaces" / workspace
    subprocess.run(["rsync", "-a", "--delete", f"{PRISTINE / pristine}/", f"{target}/"], check=True)
    return target


def build_register_only() -> None:
    import app.agent.runner  # noqa: F401  (import first: circular imports)
    from app import auth, criteria, documents, requirement_registers, workspaces

    target = restore("procurement", "procurement")
    ws = workspaces.open_workspace(auth.local_principal(), "procurement")
    # The matrix, its cycle and its rules go; what the matrix was drafted from
    # (the memorandum, the documents, the analyses) stays.
    ws.rcm.clear()
    ws.planning.pop("cycle", None)
    ws.save()
    for leftover in (target / "CycleRulesets", target / "Planning" / ".considered_rcm.json",
                     target / "Planning" / ".retired_rcm.json"):
        if leftover.is_dir():
            shutil.rmtree(leftover)
        elif leftover.exists():
            leftover.unlink()
    ws = ws.reload()
    left = [path for path in (target / "Planning" / "RCM").glob("*.json") if not path.name.startswith(".")]
    if ws.rcm or left:
        raise SystemExit(f"The matrix did not come out: {len(ws.rcm)} rows, {len(left)} files left.")
    sop = next(document for document in ws.documents if document.get("title") == SOP_TITLE)
    register = requirement_registers.from_document(ws, str(sop["id"]))
    requirement_registers.add_column(ws.reload(), register["id"], {"title": "Response", "type": "result", "scale": "response"})
    criteria.set_sources(ws.reload(), [f"{requirement_registers.KIND}.{register['id']}"])
    ws = ws.reload()
    print(
        f"register {register['id']}: {len(requirement_registers.items(requirement_registers.get(ws, register['id'])))} "
        f"requirements from '{sop['title']}'; rcm rows left: {len(ws.rcm)}; "
        f"criteria sources: {criteria.sources(ws)}"
    )
    destination = PRISTINE / "procurement-register"
    if destination.exists():
        shutil.rmtree(destination)
    shutil.copytree(target, destination, symlinks=True)
    restore("procurement", "procurement")


if __name__ == "__main__":
    copy_sources()
    build_register_only()
    for path in sorted(PRISTINE.iterdir()):
        print("pristine:", path.name)
