"""Sign-off, read the same way for every kind that has one (framework 1e).

Six kinds carry a person's sign-off, and they are six different acts:

- a risk and control matrix is **reviewed** as a whole — someone other than
  its preparer has read the risks and the controls it states. The act is the
  matrix's (``rcm_matrix:<matrix>``), and it is recorded on each of its rows
  (``review_status``), so a row added or edited afterwards puts the matrix
  back in front of the reviewer. A single row's reading (``rcm:<id>``) is
  still served, but no one is asked to sign rows one at a time;
- a finding is **confirmed** for reporting — only a confirmed finding reaches
  the report, and an auto-mode run may confirm on the auditor's delegation
  (``auditor_confirmed``, ``confirmed_by_kind``);
- a cycle ruleset is **approved** — approval is what turns proposed rules into
  rules that produce results (``approved_by``, ``approved_by_kind``);
- a document's analysis is **reviewed** — the reading the pipeline made of it
  has been checked (``review_state``). This one is optional: a person may
  review a reading, but nothing awaits it, so it is never owed in the queue
  and an unreviewed reading does not hold its document's file open;
- a free file is **signed off** as it now reads (``sign_off``);
- a skill is **accepted** — the agent drafts skills, and a draft is what a
  person has not yet accepted (``accepted``, at the skill's version).

Each keeps its own fields and its own write path, because the acts differ: a
confirmed finding goes into the report, a reviewed row does not change what
anything computes. What they share is read here: who prepared it, who signed it
and when, whether it was a person or a run acting on the auditor's delegation,
and — from the content hash recorded at the act — whether the content has
changed since. That last needs a hash at the act, which each write path now
keeps (``reviewed_sha1``, ``confirmed_sha1``, the ruleset's ``ruleset_hash``,
the file's ``sign_off.content_sha1``); a sign-off made before it was kept reads
as ``unverified`` rather than as unchanged.

States, the same for every kind:

- ``open`` — nobody has signed it;
- ``signed`` — signed, and the content is what was signed;
- ``changed_since`` — signed, and the content has moved since;
- ``unverified`` — signed before the hash was kept, so whether it moved
  cannot be said;
- ``not_applicable`` — a record no one signs any more (a superseded or
  rejected ruleset, a document with no analysis yet).

One write route signs off any of them (:func:`sign`) and withdraws (:func:`withdraw`),
dispatching to the kind's own act. Nothing in the agent runtime calls either:
a run that confirms in auto mode does so through the kind's own path, and says
so in ``by_kind``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from . import artifact_provenance, doc_tests, projection_cache
from .document_analysis import AnalysisConflict
from .artifact_hashes import canonical_sha1, material_projection, rcm_material_projection
from .workspaces import Workspace, WorkspaceError, _editor_id

STATES = ("open", "signed", "changed_since", "unverified", "not_applicable")


class SignOffConflict(AnalysisConflict):
    """The record moved since the person read it: they must read it again."""


@dataclass(frozen=True)
class Act:
    kind: str
    act: str
    label: str
    #: Whether a sign-off can be withdrawn through the route.
    withdrawable: bool = True


ACTS: dict[str, Act] = {
    "rcm_matrix": Act("rcm_matrix", "reviewed", "Reviewed"),
    "rcm": Act("rcm", "reviewed", "Reviewed"),
    "finding": Act("finding", "confirmed", "Confirmed for reporting"),
    # An approved ruleset is replaced by approving another, never unapproved:
    # results were produced under it.
    "cycle_ruleset": Act("cycle_ruleset", "approved", "Approved", withdrawable=False),
    "document_analysis": Act("document_analysis", "reviewed", "Reviewed"),
    "file": Act("file", "signed_off", "Signed off"),
    # Accepting is changed by editing the skill, or by removing it; there is
    # no state to fall back to, because a person's save is itself acceptance.
    "skill": Act("skill", "accepted", "Accepted", withdrawable=False),
}


# --------------------------------------------------------------------------- #
# Content hashes: what a sign-off is of
# --------------------------------------------------------------------------- #
#: A finding's fields that say who confirmed it, or when it was touched — not
#: what it finds. Confirming must not read as the finding changing.
FINDING_SIGN_OFF_FIELDS = frozenset({
    "auditor_confirmed", "confirmed_by", "confirmed_by_kind", "confirmed_at",
    "confirmed_sha1", "created_by", "updated", "provenance",
})


def rcm_row_sha1(row: Mapping) -> str:
    """What a reviewer of a row read: its risk-and-control definition."""

    return canonical_sha1(rcm_material_projection(dict(row)))


def finding_sha1(finding: Mapping) -> str:
    """What a confirmer of a finding read: everything it says."""

    return canonical_sha1(
        material_projection(
            {key: value for key, value in finding.items() if key not in FINDING_SIGN_OFF_FIELDS}
        )
    )


def _ruleset_sha1(record: Mapping) -> str:
    from . import cycle_rulesets

    return cycle_rulesets.canonical_sha256(cycle_rulesets.definition_of(record))


# --------------------------------------------------------------------------- #
# Reading
# --------------------------------------------------------------------------- #
def _state(signed: bool, at_sign: str | None, now: str | None) -> str:
    if not signed:
        return "open"
    if not at_sign:
        return "unverified"
    return "signed" if at_sign == now else "changed_since"


def _prepared_by(kind: str, record: Mapping, fallback: object = None) -> dict | None:
    """Who made the record: a person named on it, else its provenance.

    An RCM row names its preparer (``prepared_by``); everything else is read
    from the provenance block, a run or a person.
    """

    if fallback:
        return {"by": "person", "name": str(fallback)}
    produced = artifact_provenance.provenance(kind, record or {}).get("produced_by") or {}
    by = str(produced.get("by") or "unknown")
    if by == "unknown":
        return None
    return {
        key: value
        for key, value in {
            "by": by,
            "user_id": produced.get("user_id"),
            "run_id": produced.get("run_id"),
            "capability": produced.get("capability"),
        }.items()
        if value
    }


def _projection(
    ref: str,
    act: Act,
    *,
    state: str,
    prepared_by: dict | None,
    by: object = None,
    by_kind: str | None = None,
    at: object = None,
    sha1_at_sign_off: str | None = None,
    sha1: str | None = None,
    detail: Mapping | None = None,
) -> dict:
    return {
        "ref": ref,
        "act": act.act,
        "label": act.label,
        "state": state,
        "prepared_by": prepared_by,
        "signed_by": (
            {"id": by, "kind": by_kind or "person"} if state not in ("open", "not_applicable") else None
        ),
        "signed_at": at if state not in ("open", "not_applicable") else None,
        "sha1_at_sign_off": sha1_at_sign_off,
        "sha1": sha1,
        "withdrawable": act.withdrawable,
        **({"detail": dict(detail)} if detail else {}),
    }


def _rcm(workspace: Workspace, item_id: str, ref: str) -> dict:
    row = next((item for item in workspace.rcm if str(item.get("id")) == item_id), None)
    if row is None:
        raise WorkspaceError(f"RCM row '{item_id}' not found.")
    reviewed = str(row.get("review_status") or "draft") == "reviewed"
    now = rcm_row_sha1(row)
    return _projection(
        ref, ACTS["rcm"],
        state=_state(reviewed, row.get("reviewed_sha1"), now),
        prepared_by=_prepared_by("rcm", row, row.get("prepared_by")),
        by=row.get("reviewed_by"),
        by_kind=row.get("reviewed_by_kind"),
        at=row.get("reviewed_at"),
        sha1_at_sign_off=row.get("reviewed_sha1"),
        sha1=now,
    )


def rcm_matrix_sha1(rows: list[Mapping]) -> str:
    """What a reviewer of a matrix read: every row's definition, by id."""

    return canonical_sha1(sorted((str(row.get("id")), rcm_row_sha1(row)) for row in rows))


def _matrix_rows(workspace: Workspace, item_id: str) -> tuple[str, list[dict]]:
    from . import rcm_files

    instance = str(item_id or "").strip() or rcm_files.DEFAULT
    return instance, rcm_files.rows(workspace, instance)


def _rcm_matrix(workspace: Workspace, item_id: str, ref: str) -> dict:
    """A matrix's review: every row in it reviewed, as it now reads.

    Signed when each row is reviewed and unchanged since; ``changed_since``
    when a reviewed row moved after its review; otherwise open — a row added
    after the review leaves the matrix not reviewed as a whole.
    """

    _instance, rows = _matrix_rows(workspace, item_id)
    act = ACTS["rcm_matrix"]
    if not rows:
        return _projection(
            ref, act, state="not_applicable", prepared_by=None,
            detail={"reason": "the matrix has no rows", "rows": 0, "reviewed": 0},
        )
    reviewed = [row for row in rows if str(row.get("review_status") or "draft") == "reviewed"]
    moved = [
        row for row in reviewed
        if row.get("reviewed_sha1") and row.get("reviewed_sha1") != rcm_row_sha1(row)
    ]
    if moved:
        state = "changed_since"
    elif len(reviewed) < len(rows):
        state = "open"
    elif any(not row.get("reviewed_sha1") for row in reviewed):
        state = "unverified"
    else:
        state = "signed"
    latest = max(reviewed, key=lambda row: str(row.get("reviewed_at") or ""), default={})
    now = rcm_matrix_sha1(rows)
    preparers = {str(row.get("prepared_by") or "") for row in rows} - {""}
    agent_made = any(
        (artifact_provenance.provenance("rcm", row).get("produced_by") or {}).get("by") == "agent"
        for row in rows
    )
    prepared_by = (
        {"by": "person", "name": preparers.pop()} if len(preparers) == 1 and not agent_made
        else {"by": "agent"} if agent_made
        else _prepared_by("rcm", rows[0])
    )
    return _projection(
        ref, act,
        state=state,
        prepared_by=prepared_by,
        by=latest.get("reviewed_by"),
        by_kind=latest.get("reviewed_by_kind"),
        at=latest.get("reviewed_at"),
        sha1_at_sign_off=now if state == "signed" else None,
        sha1=now,
        detail={
            "rows": len(rows),
            "reviewed": len(reviewed),
            "changed_since": [f"rcm:{row['id']}" for row in moved][:20],
        },
    )


def _finding(workspace: Workspace, item_id: str, ref: str) -> dict:
    finding = next((item for item in workspace.findings if str(item.get("id")) == item_id), None)
    if finding is None:
        raise WorkspaceError(f"Finding '{item_id}' not found.")
    confirmed = bool(finding.get("auditor_confirmed"))
    now = finding_sha1(finding)
    kind = finding.get("confirmed_by_kind")
    return _projection(
        ref, ACTS["finding"],
        state=_state(confirmed, finding.get("confirmed_sha1"), now),
        prepared_by=_prepared_by("finding", finding),
        by=finding.get("confirmed_by"),
        # A run confirming in auto mode acted on the auditor's delegation; it
        # is the same act, and the record never reads as a person's signature.
        by_kind="agent" if kind == "agent" else "person",
        at=finding.get("confirmed_at"),
        sha1_at_sign_off=finding.get("confirmed_sha1"),
        sha1=now,
    )


def _cycle_ruleset(workspace: Workspace, item_id: str, ref: str) -> dict:
    from . import cycle_rulesets

    record = cycle_rulesets.load(workspace, item_id)
    if record is None:
        raise WorkspaceError(f"Cycle ruleset '{item_id}' not found.")
    status = str(record.get("status") or "")
    now = _ruleset_sha1(record)
    state = (
        _state(status == "approved", record.get("ruleset_hash"), now)
        if status in ("proposed", "approved")
        else "not_applicable"
    )
    return _projection(
        ref, ACTS["cycle_ruleset"],
        state=state,
        prepared_by=_prepared_by("cycle_ruleset", record),
        by=record.get("approved_by"),
        by_kind="agent" if record.get("approved_by_kind") == "agent" else "person",
        at=record.get("approved_at"),
        sha1_at_sign_off=record.get("ruleset_hash") if status == "approved" else None,
        sha1=now,
        detail={"status": status},
    )


def _document_analysis(workspace: Workspace, item_id: str, ref: str) -> dict:
    from . import document_analysis

    if not any(str(item.get("id")) == item_id for item in workspace.documents):
        raise WorkspaceError(f"Document '{item_id}' not found.")
    if document_analysis.generated_record(workspace, item_id) is None:
        return _projection(
            ref, ACTS["document_analysis"], state="not_applicable", prepared_by=None,
            detail={"reason": "the document has not been analysed"},
        )
    review = document_analysis.load_review(workspace, item_id)
    now = document_analysis.reviewed_content_sha1(workspace, item_id, review)
    return _projection(
        ref, ACTS["document_analysis"],
        state=_state(review.get("review_state") == "reviewed", review.get("reviewed_sha1"), now),
        prepared_by=_prepared_by(
            "document_analysis", document_analysis.generated_record(workspace, item_id) or {}
        ),
        by=review.get("reviewed_by"),
        at=review.get("reviewed_at"),
        sha1_at_sign_off=review.get("reviewed_sha1"),
        sha1=now,
    )


def _file(workspace: Workspace, item_id: str, ref: str) -> dict:
    from . import engagement_files, free_files

    if engagement_files.is_projected_id(item_id):
        return file_summary(workspace, item_id)
    record = free_files.get(workspace, item_id)
    signed = record.get("sign_off") if isinstance(record.get("sign_off"), Mapping) else None
    now = free_files.content_sha1(record)
    return _projection(
        ref, ACTS["file"],
        state=_state(bool(signed), (signed or {}).get("content_sha1"), now),
        prepared_by=_prepared_by("file", record),
        by=(signed or {}).get("user_id"),
        at=(signed or {}).get("at"),
        sha1_at_sign_off=(signed or {}).get("content_sha1"),
        sha1=now,
    )


def _skill(workspace: Workspace, item_id: str, ref: str) -> dict:
    from . import skills

    meta = skills.load_skill(workspace, item_id)["meta"]
    accepted = meta.get("accepted") if isinstance(meta.get("accepted"), Mapping) else None
    now = str(meta.get("version") or "")
    draft = bool(meta.get("draft"))
    if accepted is None and not draft:
        # Saved by a person before acceptance was recorded: the agent never
        # writes over such a skill, so its current version is theirs.
        produced = (meta.get("provenance") or {}).get("produced_by") or {}
        accepted = {"user_id": produced.get("user_id"), "at": meta.get("updated"), "version": now}
    return _projection(
        ref, ACTS["skill"],
        state=_state(not draft and accepted is not None, (accepted or {}).get("version"), now),
        prepared_by=_prepared_by("skill", meta),
        by=(accepted or {}).get("user_id"),
        at=(accepted or {}).get("at"),
        sha1_at_sign_off=(accepted or {}).get("version"),
        sha1=now,
        detail={"status": skills.status(meta), "scope": meta.get("scope")},
    )


_READERS = {
    "rcm_matrix": _rcm_matrix,
    "rcm": _rcm,
    "finding": _finding,
    "cycle_ruleset": _cycle_ruleset,
    "document_analysis": _document_analysis,
    "file": _file,
    "skill": _skill,
}


def signable(kind: str) -> bool:
    return kind in _READERS


def of(workspace: Workspace, ref: str) -> dict:
    """The sign-off of one record, or of one file (its records summed)."""

    kind, separator, item_id = str(ref).partition(":")
    if not separator or not item_id:
        raise WorkspaceError(f"Invalid reference '{ref}'.")
    reader = _READERS.get(kind)
    if reader is None:
        raise WorkspaceError(
            f"A {kind} has no sign-off; the kinds that do are "
            f"{', '.join(sorted(_READERS))}."
        )
    return reader(workspace, item_id, str(ref))


def file_summary(
    workspace: Workspace, file_id: str, members: list[str] | None = None
) -> dict:
    """A projected file's sign-off: its signable records, counted by state.

    A file is signed when every record in it that anyone signs is; it is
    ``partly`` signed when some are, and says which records moved since.
    A file holding nothing anyone signs (the report, the analyses) says so.
    ``members`` spares a caller that already listed the file (the folder
    view) listing it again.
    """

    from . import engagement_files

    if members is None:
        members = engagement_files.members(workspace, file_id)
    # A matrix's file is reviewed as the matrix: its rows are not signed one
    # by one, and its rulesets are approved on the cycle page.
    if file_id.startswith("rcm."):
        reading = of(workspace, f"rcm_matrix:{file_id.split('.', 1)[1]}")
        return {
            "ref": f"file:{file_id}",
            "state": reading["state"] if reading["state"] != "unverified" else "signed",
            "records": int((reading.get("detail") or {}).get("rows") or 0),
            "counts": {reading["state"]: 1},
            "changed_since": list((reading.get("detail") or {}).get("changed_since") or []),
            "matrix": f"rcm_matrix:{file_id.split('.', 1)[1]}",
        }
    members = [ref for ref in members if signable(ref.split(":", 1)[0])]
    # A document's file holds the document; its analysis is what is reviewed,
    # and reviewing it is optional: an unreviewed reading owes nothing.
    if file_id.startswith("document."):
        reading = of(workspace, f"document_analysis:{file_id.split('.', 1)[1]}")
        if reading["state"] == "open":
            return {
                "ref": f"file:{file_id}", "state": "not_applicable", "records": 0,
                "counts": {}, "changed_since": [],
            }
        members = [reading["ref"]]
    counts = {state: 0 for state in STATES}
    changed: list[str] = []
    for ref in members:
        state = of(workspace, ref)["state"]
        counts[state] += 1
        if state == "changed_since":
            changed.append(ref)
    applicable = sum(value for key, value in counts.items() if key != "not_applicable")
    signed = counts["signed"] + counts["unverified"]
    if not applicable:
        state = "not_applicable"
    elif counts["changed_since"]:
        state = "changed_since"
    elif signed == applicable:
        state = "signed"
    elif signed or counts["changed_since"]:
        state = "partly"
    else:
        state = "open"
    return {
        "ref": f"file:{file_id}",
        "state": state,
        "records": applicable,
        "counts": {key: value for key, value in counts.items() if value},
        "changed_since": changed[:20],
    }


# --------------------------------------------------------------------------- #
# The review queue: what awaits a person, across the acts
# --------------------------------------------------------------------------- #
#: The order the queue shows the acts in: what reaches the report first, then
#: what the plan stands on, then what the pipeline and the agent wrote.
#: A document reading's review is optional, so it is never owed here; nor is a
#: single matrix row, which is reviewed as part of its matrix.
QUEUE_ORDER = ("finding", "rcm_matrix", "cycle_ruleset", "file", "skill")
#: The states a person still owes something for.
AWAITING = ("changed_since", "open")


def _queue_refs(workspace: Workspace) -> list[str]:
    from . import cycle_rulesets, rcm_files, skills

    refs: list[str] = []
    for finding in workspace.findings:
        # An absorbed finding is reported through its lead, never confirmed.
        if str((finding.get("consolidation") or {}).get("role") or "") != "absorbed":
            refs.append(f"finding:{finding['id']}")
    refs.extend(f"rcm_matrix:{matrix['id']}" for matrix in rcm_files.instances(workspace))
    refs.extend(
        f"cycle_ruleset:{record['ruleset_id']}"
        for record in cycle_rulesets.list_rulesets(workspace)
        if record.get("ruleset_id") and record.get("status") == "proposed"
    )
    refs.extend(f"file:{item['id']}" for item in workspace.files)
    refs.extend(f"skill:{meta['name']}" for meta in skills.list_skills(workspace))
    return refs


def queue(workspace: Workspace) -> dict:
    """Every record a person still owes a sign-off, grouped by act.

    A record is owed while it is ``open`` or has ``changed_since`` its
    sign-off; a moved one comes first in its act, since a person already
    vouched for what it no longer says. A finding that cannot be confirmed
    yet carries its support issues as ``blocked`` rather than a promise the
    act would refuse. Nothing here signs: each item is signed through
    :func:`sign`, its own kind's act.
    """

    return projection_cache.cached_for_workspace(
        workspace, "sign_off_queue", lambda current: _queue(current)
    )


def _queue(workspace: Workspace) -> dict:
    with doc_tests.request_cache_scope():
        return _compute_queue(workspace)


def _compute_queue(workspace: Workspace) -> dict:

    from . import findings
    from .agent import artifact_index

    titles = {
        entry["ref"]: str(entry.get("title") or "")
        for entry in artifact_index.build(workspace)["entries"]
    }
    by_finding = {str(item["id"]): item for item in workspace.findings}
    groups: dict[str, list[dict]] = {kind: [] for kind in QUEUE_ORDER}
    for ref in _queue_refs(workspace):
        kind, _separator, item_id = ref.partition(":")
        try:
            reading = of(workspace, ref)
        except WorkspaceError:
            continue
        if reading["state"] not in AWAITING:
            continue
        if kind == "rcm_matrix":
            from . import rcm_files

            title = rcm_files.title_of(workspace, item_id)
        else:
            title = titles.get(ref) or item_id
        item = {**reading, "kind": kind, "id": item_id, "title": title}
        if kind == "finding":
            issues = findings.support_issues(workspace, by_finding[item_id])
            if issues:
                item["blocked"] = issues
        groups[kind].append(item)
    ordered = []
    for kind in QUEUE_ORDER:
        items = sorted(
            groups[kind],
            key=lambda item: (AWAITING.index(item["state"]), item["title"].lower()),
        )
        if items:
            act = ACTS[kind]
            ordered.append({
                "kind": kind, "act": act.act, "label": act.label,
                "count": len(items), "items": items,
            })
    return {"groups": ordered, "count": sum(group["count"] for group in ordered)}


# --------------------------------------------------------------------------- #
# Writing: the one route, each kind's own act
# --------------------------------------------------------------------------- #
def _as_matrix(ref: str) -> str:
    """A matrix's file is signed as its matrix."""

    kind, _separator, item_id = str(ref).partition(":")
    if kind == "file" and item_id.startswith("rcm."):
        return f"rcm_matrix:{item_id.split('.', 1)[1]}"
    return str(ref)


def sign(workspace: Workspace, ref: str, *, sha1: str | None = None) -> dict:
    """A person signs one record off as it now reads.

    With ``sha1`` — the content hash they read — only if it still reads so;
    otherwise :class:`SignOffConflict`. The act is the kind's own: a row is
    marked reviewed, a finding confirmed (its support checks still apply), a
    ruleset approved (revalidated against today's schemas), an analysis
    reviewed, a file signed off.
    """

    ref = _as_matrix(ref)
    current = of(workspace, ref)
    if "act" not in current:
        raise WorkspaceError("A file of records is signed off record by record.")
    if current["state"] == "not_applicable":
        raise WorkspaceError(f"'{ref}' is not awaiting anyone's sign-off.")
    if sha1 and sha1 != current["sha1"]:
        raise SignOffConflict(
            f"'{ref}' changed since you read it; read it again before signing it off."
        )
    kind, _separator, item_id = str(ref).partition(":")
    who = _editor_id()
    if kind == "rcm_matrix":
        _instance, rows = _matrix_rows(workspace, item_id)
        for row in rows:
            reviewed = str(row.get("review_status") or "draft") == "reviewed"
            if reviewed and row.get("reviewed_sha1") == rcm_row_sha1(row):
                continue
            if reviewed:
                # Reviewed before it moved, or before the hash was kept: what
                # is reviewed now is the row as it reads now.
                workspace.update_rcm(str(row["id"]), {"review_status": "draft"})
            workspace.update_rcm(str(row["id"]), {"review_status": "reviewed"})
    elif kind == "rcm":
        if current["state"] in ("changed_since", "unverified"):
            # A new review of a row already marked reviewed: what is reviewed
            # now is the row as it reads now.
            workspace.update_rcm(item_id, {"review_status": "draft"})
        workspace.update_rcm(item_id, {"review_status": "reviewed"})
    elif kind == "finding":
        from . import findings

        findings.confirm(workspace, item_id, confirmed_by=who or "", confirmed_by_kind="auditor")
    elif kind == "cycle_ruleset":
        from . import cycle_rulesets

        cycle_rulesets.approve(
            workspace, item_id, approved_by=who or "auditor", approved_by_kind="auditor"
        )
    elif kind == "document_analysis":
        from . import document_analysis

        document_analysis.set_review_state(workspace, item_id, "reviewed")
    elif kind == "file":
        from . import free_files

        free_files.sign_off(workspace, item_id)
    elif kind == "skill":
        from . import skills

        skills.accept(workspace, item_id, version=current["sha1"])
    return of(workspace.reload(), ref)


def sign_many(workspace: Workspace, items: list[Mapping[str, object]]) -> dict:
    """Sign off a batch of records, each through its own kind's act.

    Records are processed in order against the latest workspace state so one
    conflicting or blocked item never prevents the rest from succeeding. Every
    validation, support check, and ``sha1`` conflict guard from :func:`sign`
    still applies to each item.
    """

    signed: list[dict] = []
    skipped: list[dict] = []
    current_ws = workspace
    with doc_tests.request_cache_scope():
        for entry in items:
            if not isinstance(entry, Mapping):
                raise WorkspaceError("Each item in a sign-off batch must be an object with ref.")
            ref = str(entry.get("ref") or "").strip()
            if not ref:
                raise WorkspaceError("Name what is signed off, as ref.")
            sha1 = str(entry.get("sha1") or "") or None
            try:
                result = sign(current_ws, ref, sha1=sha1)
            except SignOffConflict as exc:
                skipped.append({"ref": ref, "reason": str(exc), "conflict": True})
            except WorkspaceError as exc:
                skipped.append({"ref": ref, "reason": str(exc), "conflict": False})
            else:
                signed.append(result)
                current_ws = current_ws.reload()
    return {
        "signed": signed,
        "signed_count": len(signed),
        "skipped": skipped,
        "skipped_count": len(skipped),
    }


def withdraw(workspace: Workspace, ref: str) -> dict:
    """A person withdraws a sign-off; the record is open again."""

    ref = _as_matrix(ref)
    current = of(workspace, ref)
    if "act" not in current:
        raise WorkspaceError("A file of records is signed off record by record.")
    if not current["withdrawable"]:
        raise WorkspaceError(
            "An approved ruleset is not withdrawn: results were produced under it. "
            "Approve another to supersede it."
        )
    kind, _separator, item_id = str(ref).partition(":")
    if kind == "rcm_matrix":
        _instance, rows = _matrix_rows(workspace, item_id)
        for row in rows:
            if str(row.get("review_status") or "draft") == "reviewed":
                workspace.update_rcm(str(row["id"]), {"review_status": "draft"})
    elif kind == "rcm":
        workspace.update_rcm(item_id, {"review_status": "draft"})
    elif kind == "finding":
        from . import findings

        findings.withdraw_confirmation(workspace, item_id)
    elif kind == "document_analysis":
        from . import document_analysis

        document_analysis.set_review_state(workspace, item_id, "needs_review")
    elif kind == "file":
        from . import free_files

        free_files.withdraw_sign_off(workspace, item_id)
    return of(workspace.reload(), ref)


__all__ = [
    "ACTS",
    "FINDING_SIGN_OFF_FIELDS",
    "STATES",
    "SignOffConflict",
    "file_summary",
    "finding_sha1",
    "of",
    "queue",
    "rcm_matrix_sha1",
    "rcm_row_sha1",
    "sign",
    "sign_many",
    "signable",
    "withdraw",
]
