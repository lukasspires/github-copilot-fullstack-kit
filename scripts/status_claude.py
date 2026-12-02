#!/usr/bin/env python3
"""scripts/status_claude.py — observes `launched -> working -> waiting_approval
-> finished` (G2) via `claude agents --json --all`. Never causes a
transition, never answers a prompt: when `waitingFor: permission prompt`,
prints the literal instruction `claude attach <id>` and stops.

Minimum tested Claude CLI version: 2.1.306 — `cwd` confirmed present on
every listed session (background and interactive), and the end-of-turn
`blocked`/`idle` and `working`/`idle` states observed, on this version; see
docs/agent-workflow.md's "Claude Code" section. Filters by `cwd` and/or
title prefix, per the handoff (not title prefix alone).

Read-only by default: never writes anything unless the optional `--state
PATH` and `--nn N` are both supplied (tooling-gaps-fix Finding 2; `--nn`
alone remains a pure, non-persisting filter — RISK 2 relaxation), in which
case exactly one matched session's observed G2 transition is persisted
into that `state.toml` (never anywhere else). Every native-manager call is
injectable (`list_sessions`, default `scripts.common.list_manager_sessions`);
no test here touches the real installed CLI or a real `state.toml` under
`.agent-state/`.
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime
import sys
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts import common, handoff_sync, task_paths
from scripts.locks import atomic_write_text, run_guard
from scripts import state as state_module

ATTACH_INSTRUCTION = "claude attach {id}"

FINISHED_STATES = frozenset({"done", "stopped", "failed"})

# A session listed idle right after launch has not necessarily started its
# turn (F6 acceptance A3: idle 0.3 s after launch, before any output). While
# an assignment is still `launched`, an idle end of turn becomes `finished`
# only after this grace, counted from the `launched` event; a session that
# really ended at once (e.g. a usage limit) still reaches receipt_missing.
LAUNCH_IDLE_GRACE = datetime.timedelta(seconds=60)

# Finding 2 (tooling-gaps-fix): classifications that map to a recordable G2
# target state. "unknown" (and a `None` classification, no matching
# session) are deliberately absent — never written (Finding 3's guard
# extends to persistence too: an unresolved/transient classification must
# never itself cause a state.toml write).
G2_TARGET_BY_CLASSIFICATION: dict[str, str] = {
    "working": "working",
    "waiting_approval": "waiting_approval",
    "finished": "finished",
}


class ObservationConflict(RuntimeError):
    """The assignment or the snapshot preconditions changed during observation."""


def _now() -> datetime.datetime:
    return datetime.datetime.now().astimezone()


def _launched_at(assignment: state_module.Assignment) -> datetime.datetime | None:
    return next((e.at for e in reversed(assignment.events) if e.to == "launched"), None)


def observed_state(
    assignment: state_module.Assignment,
    session: dict | None,
    *,
    at: datetime.datetime,
    classification: str | None = None,
) -> str | None:
    """The classification this observation may record for `assignment`, or None to defer.

    The one rule every caller that persists an observation uses (runner,
    accept, status CLI, watch). Pure: reads only its arguments.

    `session`, when given, is the authoritative evidence and `classification`
    is ignored; without it, `classification` keeps the older API working.
    Returns `"working"`, `"waiting_approval"` or `"finished"`; None for an
    `"unknown"`/absent observation and for a `finished` that is not yet
    evidence the turn ended: while the node is still `launched`, anything
    but a native terminal state (`done`/`stopped`/`failed`) is finished only
    once `LAUNCH_IDLE_GRACE` has elapsed since the `launched` event. That
    includes a `finished` indication without a session (it may be an idle
    end of turn) and needs a launch timestamp comparable with `at`: without
    one, idle never proves the end. Transition legality and no-ops stay with
    `scripts.state` and the caller.
    """

    if session is not None:
        classification = classify_session(session)
    if classification not in G2_TARGET_BY_CLASSIFICATION:
        return None
    if classification != "finished" or assignment.state != "launched":
        return classification
    if session is not None and session.get("state") in FINISHED_STATES:
        return classification
    launched_at = _launched_at(assignment)
    if launched_at is None or launched_at.tzinfo is None or at.tzinfo is None:
        return None
    return classification if at - launched_at >= LAUNCH_IDLE_GRACE else None


def record_observed_transition(
    state_path: str,
    nn: int,
    classification: str | None,
    *,
    at: datetime.datetime | None = None,
    session: dict | None = None,
    git_snapshot: Callable[[str], str] | None = None,
    expected: state_module.Assignment | None = None,
    raise_on_conflict: bool = False,
) -> bool:
    """Persist one observed G2 transition into `state.toml` (Finding 2).

    Decides through `observed_state` (with `session` as the evidence when
    given), maps the result to its G2 target state and appends the event via
    `scripts.state.append_event`/`can_transition` — transition legality is
    never reimplemented here. Returns `True` iff a write happened.

    Writes nothing (returns `False`) when: `observed_state` defers (an
    `"unknown"`/`None` observation — Finding 3's guard — or a `finished`
    on a still `launched` node inside `LAUNCH_IDLE_GRACE`, or without a
    usable launch timestamp); the assignment is already in the target state
    (a no-op is not a duplicate event); or the observed transition would be
    illegal for the assignment's current recorded state, in which case a
    warning is printed to stderr instead of raising or corrupting
    `state.toml` (a defensive guard, not expected to trigger in normal use —
    e.g. `launch-claude` was never run so the assignment is still
    `prepared`, but the manager reports `working` for an unrelated reason).

    Pass the assignment read before the manager query as `expected` to
    discard a stale result. With `raise_on_conflict`, report a failed
    comparison as `ObservationConflict` so polling callers can retry.
    """

    def conflict() -> bool:
        if raise_on_conflict:
            raise ObservationConflict()
        return False

    classification = classify_session(session) if session is not None else classification
    if classification not in G2_TARGET_BY_CLASSIFICATION:
        return False
    path = task_paths.validate_explicit_state(state_path)
    with run_guard(path.parent):
        doc = state_module.read_state(path)
        assignment = doc.get_assignment(nn)
        if expected is not None and assignment != expected:
            return conflict()
        managed = task_paths.STATE_DIR in path.parts
        if session is not None and (managed or assignment.native.id) and (
            not assignment.native.id or assignment.native.id != session.get("id")
        ):
            return False
        at = at or _now()
        observed = observed_state(assignment, session, at=at, classification=classification)
        target = G2_TARGET_BY_CLASSIFICATION.get(observed)
        if target is None or assignment.state == target:
            return False
        if not state_module.can_transition(assignment.state, target):
            print(
                f"warning: observed classification {observed!r} would require an illegal "
                f"G2 transition for nn={nn} ({assignment.state} -> {target}); skipping state.toml write",
                file=sys.stderr,
            )
            return False

        snapshot_path, snapshot = None, None
        if managed:
            handoff_sync.validate_task_document(path, doc, path.parents[4])
        if managed and target == "finished" and state_module.mode_for_role(assignment.role) == "writer":
            # Lazy import: the runner uses this observer and provides the shared snapshot format.
            from scripts.marina import envelope, runner

            snapshot_path = runner.task_file(path.parent, runner.git_after_path(path.parent, nn).name)
            if not snapshot_path.exists():
                env = envelope.envelope_from_doc(doc)
                snapshot = runner.git_after_text(assignment, env, git_snapshot or common.git_snapshot)

        def record(fresh: state_module.StateDoc) -> bool:
            current = fresh.get_assignment(nn)
            if fresh.task.created_at != doc.task.created_at or current != assignment:
                return conflict()
            if managed:
                handoff_sync.validate_task_document(path, fresh, path.parents[4])
            if snapshot_path is not None:
                if fresh.envelope != doc.envelope:
                    return conflict()
                checked = task_paths.validate_task_file(snapshot_path, task_dir=path.parent)
                if not checked.exists():
                    if snapshot is None:
                        return conflict()
                    atomic_write_text(checked, snapshot, within=path.parent)
            current.native.last_seen = observed
            current.native.last_seen_at = at
            state_module.append_event(current, target, by="status", at=at)
            fresh.task.updated_at = at
            return True

        return state_module.update_state(path, record)

def is_idle_end_of_turn(session: dict) -> bool:
    """`blocked` or `working` with `status: idle` and no waitingFor.

    A background session that ended its turn can stay `blocked` (dontAsk after
    denials; docs/achados-f1-spike-hooks-e-juiza-2026-10.md, Q2) or `working`
    (seen for minutes in the F6 acceptance run) like this. The receipt, not
    this classification, establishes acceptance.
    """

    return (
        session.get("state") in ("blocked", "working")
        and session.get("status") == "idle"
        and not session.get("waitingFor")
    )


def classify_session(session: dict) -> str:
    """One of "working" / "waiting_approval" / "finished" / "unknown".

    "unknown" covers an interactive session that documentedly omits
    `state`/`status` — not a schema error (docs/agent-workflow.md:
    "interactive sessions may omit state/status/waitingFor").
    """

    common.validate_manager_session_schema(session)
    if session.get("status") == "waiting" and session.get("waitingFor") == "permission prompt":
        return "waiting_approval"
    state = session.get("state")
    if is_idle_end_of_turn(session):
        return "finished"
    if state == "working":
        return "working"
    if state in FINISHED_STATES:
        return "finished"
    return "unknown"


def session_nn(name: str) -> int | None:
    """Parse the `nn` segment out of a session title.

    Follows the kit's "<task> — <role> — <nn> — <type>" naming convention
    (docs/agent-workflow.md's "Claude Code" example): exactly four
    " — "-separated segments, the third being the numeric `nn`. Returns
    `None` (never raises) when `name` does not have this shape or the
    third segment is not an integer, so filtering by `--nn` on a
    differently-shaped title simply excludes it rather than erroring.
    """

    parts = name.split(" — ")
    if len(parts) != 4:
        return None
    try:
        return int(parts[2].strip())
    except ValueError:
        return None


def find_task_sessions(
    sessions: list[dict],
    *,
    cwd: str | None = None,
    title_prefix: str | None = None,
    native_id: str | None = None,
    nn: int | None = None,
) -> list[dict]:
    """Sessions matching every filter actually supplied (`cwd`, `title_prefix`,
    `native_id`, `nn` — every one given must match, not "any is sufficient").

    Real evidence this matters: the kit_root is shared by every session
    launched from it, so filtering by `cwd` alone can match an unrelated
    session (confirmed against the real installed manager on 2026-09-19 —
    see the receipt). Passing no filter at all matches nothing (never
    "everything"), so a missing filter cannot silently widen scope.

    `native_id`/`nn` (Finding 1, `02-reviewer-receipt.md`) let a caller
    holding one assignment's own `state.toml` disambiguate to that exact
    session — by its recorded `native.id`, or by the `nn` segment of its
    title — when `cwd`/`title_prefix` alone still match more than one
    session of the same task (the normal shape once a task has more than
    one assignment). `status_claude`'s own multi-match `report()`/`main()`
    behavior is unaffected when these two are left unset; `watch_claude`'s
    single-outcome `run_watch` is the caller that turns a remaining
    multi-match into a loud error rather than silently picking one.
    """

    hits: list[dict] = []
    for session in sessions:
        common.validate_manager_session_schema(session)
        if cwd is None and title_prefix is None and native_id is None and nn is None:
            continue
        if cwd is not None and session.get("cwd") != cwd:
            continue
        if title_prefix is not None and not session.get("name", "").startswith(title_prefix):
            continue
        if native_id is not None and session.get("id") != native_id:
            continue
        if nn is not None and session_nn(session.get("name", "")) != nn:
            continue
        hits.append(session)
    return hits


@dataclasses.dataclass
class StatusLine:
    name: str
    id: str | None
    classification: str
    attach_message: str | None


def report(sessions: list[dict]) -> list[StatusLine]:
    lines: list[StatusLine] = []
    for session in sessions:
        classification = classify_session(session)
        session_id = session.get("id")
        attach_message = ATTACH_INSTRUCTION.format(id=session_id) if classification == "waiting_approval" else None
        lines.append(
            StatusLine(
                name=session.get("name", "?"), id=session_id, classification=classification, attach_message=attach_message
            )
        )
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="status-claude", description="Report working/waiting_approval/finished for matching sessions."
    )
    parser.add_argument("--cwd", default=None)
    parser.add_argument("--title-prefix", default=None)
    parser.add_argument("--id", dest="native_id", default=None, help="exact recorded native.id, to disambiguate one assignment")
    parser.add_argument("--nn", type=int, default=None, help="exact assignment nn, to disambiguate one assignment")
    parser.add_argument(
        "--state",
        default=None,
        help="state.toml path; requires --nn (to know which assignment to persist "
        "to) and persists the one matched session's observed G2 transition "
        "(Finding 2). --nn alone, without --state, remains a pure disambiguation "
        "filter with no persistence (tooling-gaps-fix RISK 2: --nn-alone usage "
        "was already reviewed and endorsed by a prior task; only --state without "
        "--nn is genuinely ambiguous and rejected)",
    )
    args = parser.parse_args(argv)

    if args.cwd is None and args.title_prefix is None and args.native_id is None and args.nn is None:
        print("error: at least one of --cwd/--title-prefix/--id/--nn is required", file=sys.stderr)
        return 2

    if args.state is not None and args.nn is None:
        print("error: --state requires --nn (to know which assignment to persist to)", file=sys.stderr)
        return 2

    expected = None
    if args.state is not None:
        # Plan stage 3: the same confinement as `scripts.state` before anything is read or written.
        try:
            path = task_paths.validate_explicit_state(args.state)
            expected = state_module.read_state(path).get_assignment(args.nn)
        except (state_module.StateError, task_paths.TaskPathError, OSError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2

    try:
        sessions = common.list_manager_sessions()
    except common.ManagerUnavailable as exc:
        print(f"NOTE: native manager unavailable: {exc}")
        return 0

    matches = find_task_sessions(
        sessions, cwd=args.cwd, title_prefix=args.title_prefix, native_id=args.native_id, nn=args.nn
    )
    if not matches:
        print("no matching sessions")
        return 0

    saw_waiting_approval = False
    lines = report(matches)
    for line in lines:
        print(f"{line.name}: {line.classification}" + (f" (id={line.id})" if line.id else ""))
        if line.attach_message:
            print(f"  {line.attach_message}")
            saw_waiting_approval = True

    if args.state is not None and args.nn is not None:
        if len(matches) == 1:
            try:
                record_observed_transition(
                    args.state, args.nn, lines[0].classification, at=_now(), session=matches[0], expected=expected,
                )
            except (state_module.StateError, task_paths.TaskPathError, handoff_sync.HandoffError,
                    common.GitCommandFailed, OSError) as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 2
        else:
            print(
                f"warning: {len(matches)} sessions match nn={args.nn}; cannot unambiguously "
                f"persist to {args.state}",
                file=sys.stderr,
            )

    return 1 if saw_waiting_approval else 0


if __name__ == "__main__":
    sys.exit(main())
