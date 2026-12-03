"""Whether an artifact is current against what it was derived from.

File model step 1d (docs/agentic-audit-framework.md). An artifact's
provenance names its parents and the hash each had when it was committed;
this module recomputes those hashes through :func:`artifact_hashes.parent_hashes`
— the projection every commit is guarded on — and says which moved. Because
the stamp *is* the commit guard, an artifact is stale exactly when redrafting
it would have conflicted had the draft been in flight.

Two readers, one comparison. Capability readiness
(``agent.capabilities._shared.currency``) decides whether to reschedule a
stage, and keeps deciding it its own way; the artifact index uses the same
comparison to say, for every listed artifact, ``current``, ``stale``,
``unstamped`` or ``unverifiable``. Live parents (:data:`artifact_kinds.LIVE_REFS`,
the memorandum) are recorded but never hold anything stale.
"""

from __future__ import annotations

from collections.abc import Mapping

from . import artifact_kinds, artifact_provenance
from .artifact_hashes import parent_hashes
from .workspaces import Workspace, WorkspaceError

STATES = ("current", "stale", "unstamped", "unverifiable")


def moved_parents(
    workspace: Workspace,
    parents: Mapping[str, str],
    *,
    memo: dict[str, str] | None = None,
) -> tuple[str, ...]:
    """The stamped parents whose hash is no longer what was stamped.

    ``memo`` caches recomputed hashes across calls: a listing asks about the
    memorandum and the cycle once per matrix row, and hashing them once is
    the difference between one projection and thirty.
    """

    cache = memo if memo is not None else {}
    wanted = [str(ref) for ref in parents if str(ref) not in cache]
    if wanted:
        cache.update(parent_hashes(workspace, wanted))
    return tuple(
        str(ref) for ref, value in parents.items() if cache.get(str(ref)) != str(value)
    )


def assess(
    workspace: Workspace,
    record: Mapping | None,
    *,
    memo: dict[str, str] | None = None,
) -> dict:
    """One artifact's currency, read from its stored provenance.

    ``unstamped`` — it records no parents, which is every artifact committed
    before stamping existed and every input; "we cannot tell" is not evidence
    that something is wrong. ``unverifiable`` — a parent ref this workspace can
    no longer project.
    """

    return assess_parents(workspace, artifact_provenance.parents_of(record), memo=memo)


def assess_parents(
    workspace: Workspace,
    parents: Mapping[str, str],
    *,
    memo: dict[str, str] | None = None,
) -> dict:
    """:func:`assess`, for a caller already holding the parent stamp."""

    parents = {str(ref): str(value) for ref, value in dict(parents or {}).items()}
    live = sorted(ref for ref in parents if ref in artifact_kinds.LIVE_REFS)
    held = {ref: value for ref, value in parents.items() if ref not in artifact_kinds.LIVE_REFS}
    if not held:
        return {
            "state": "unstamped" if not parents else "current",
            "moved": [],
            **({"live": live} if live else {}),
        }
    try:
        moved = moved_parents(workspace, held, memo=memo)
    except WorkspaceError as error:
        return {"state": "unverifiable", "moved": [], "reason": str(error)}
    return {
        "state": "stale" if moved else "current",
        "moved": list(moved),
        **({"live": live} if live else {}),
    }


__all__ = ["STATES", "assess", "assess_parents", "moved_parents"]
