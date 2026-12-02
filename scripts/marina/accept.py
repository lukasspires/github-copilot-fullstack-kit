"""scripts/marina/accept.py — `marina accept`: close one node the way `marina run` would.

A node launched by the manual procedure (`launch_node`) ends without a run
to record its end. `accept_node` does, for that one node, what the run's
loop does after the session ends, reusing its rules:

1. for a writer without `git-after-NN.txt`, write it with `git_snapshot` of
   each target (`run_files.git_after_text`, the run's own rule), before any
   transition;
2. `finished` (when the node is still `launched`/`working`/`waiting_approval`);
3. `receipt_received`, or `receipt_missing` when the receipt is absent;
4. `receipt_lint.lint_file`: `receipt_invalid` with the first error as the
   note, or `receipt_validated` with the `receipt_summary`;
5. the closed state from `closing.plan_close`.

Each step resumes from the state the node is in. Events use
`by = "marina-accept"` through `append_event` (so `G2_TRANSITIONS` is
enforced) and `update_state`.

It refuses, writing nothing, when the node does not exist or is not
launched yet, when a `marina run` holds a live lock on the task, or, for a
node still in a session state, unless the native manager shows exactly one
session for its `native.id` and `status_claude.observed_state` reads it as
`finished` (the run's own rule): an empty `native.id`, no match, more than
one match, a session still working or waiting for approval, an `unknown`
session, an idle end of turn on a node still `launched` inside
`LAUNCH_IDLE_GRACE` (or without a usable launch timestamp) or an
unavailable manager all refuse. A node already past `finished` is not
re-checked against the manager. A node on `native.platform = "unavailable"`
(main-session fallback) is accepted without consulting the manager. A node
already in a terminal state is left alone: no transition, no refusal, so a
second run is harmless.

Acceptance holds the task execution lock while it collects evidence and
records the plan.

When the node ends `receipt_missing` or `receipt_invalid`, it looks for a
usage limit in the session transcript like the run does (`usage_limit.detect`,
through the manager item for `native.id`; best effort, never a refusal),
records the same note (`usage_limit.with_note`) and returns it in
`AcceptResult.usage_limit` for the CLI to show.

Plan stage 3: it refuses, reading nothing, a state path that is not the
canonical task's (scripts/task_paths.py), and, writing nothing, a journal,
handoff, receipt, lock or `git-after` that is not a direct, non-symlinked
file of that task directory; the receipt and handoff it lints are the
task's own files, never a destination taken from the state payload.

Every check that can fail (manager, Git snapshot, receipt lint, the
`git-after` write) runs before the first `state.toml` write. It never answers a native approval and writes only inside
the task directory.

Minimum tested Claude CLI version: 2.1.306 — through the manager listing
(`common.list_manager_sessions`, `status_claude.classify_session`).
"""

from __future__ import annotations

import dataclasses
import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from scripts import common, handoff_sync, receipt_lint, status_claude, task_paths
from scripts.marina import envelope as env_mod
from scripts.marina import closing, run_files, usage_limit
from scripts.locks import RUN_LOCK_NAME, LockUnavailable, atomic_write_text, run_guard
from scripts.state import TERMINAL_STATES, Assignment, StateError, append_event, read_state, update_state
from scripts.state.model import mode_for_role

if TYPE_CHECKING:
    from scripts.marina import runner

BY = "marina-accept"
_ACCEPTABLE = (*closing.SESSION_STATES, *closing.RECEIPT_STATES)


@dataclasses.dataclass
class AcceptDeps:
    list_sessions: Callable[[], list[dict]]
    git_snapshot: Callable[[str], str]
    now: Callable[[], datetime.datetime]
    pid_alive: Callable[[int], bool]
    projects_root: Path = dataclasses.field(default_factory=usage_limit.default_projects_root)


@dataclasses.dataclass
class AcceptResult:
    transitions: list[str]
    final_state: str
    refused: str | None
    usage_limit: usage_limit.UsageLimit | None = None


def deps_from_runner(deps: runner.RunnerDeps) -> AcceptDeps:
    """The subset of the run's boundaries that `accept_node` uses."""

    return AcceptDeps(list_sessions=deps.list_sessions, git_snapshot=deps.git_snapshot, now=deps.now,
                      pid_alive=deps.pid_alive, projects_root=deps.projects_root)


def _session_match(a: Assignment, deps: AcceptDeps) -> tuple[str | None, dict | None]:
    """Collect the manager item for `native.id` or explain why it is unavailable."""

    if a.native.platform == "unavailable" or not a.native.id:
        return None, None
    try:
        sessions = deps.list_sessions()
        matches = status_claude.find_task_sessions(sessions, native_id=a.native.id)
    except (common.ManagerUnavailable, common.ManagerSchemaError) as exc:
        return f"native manager unavailable: {exc}", None
    if not matches:
        return "session not found in manager", None
    if len(matches) > 1:
        return "more than one session matches", None
    return None, matches[0]


def _detect_usage_limit(a: Assignment, session: dict | None, deps: AcceptDeps) -> usage_limit.UsageLimit | None:
    """The usage limit in `a`'s transcript, like the run's; None when unknown (never raises)."""

    if session is None:
        if a.native.platform == "unavailable" or not a.native.id:
            return None
        try:
            matches = status_claude.find_task_sessions(deps.list_sessions(), native_id=a.native.id)
        except Exception:  # noqa: BLE001 — best effort: the limit is an annotation, not a check
            return None
        if len(matches) != 1:
            return None
        session = matches[0]
    sid = session.get("sessionId")
    if not isinstance(sid, str):
        return None
    try:
        local_tz = deps.now().tzinfo
    except Exception:  # noqa: BLE001
        local_tz = None
    return usage_limit.detect(sid, deps.projects_root, local_tz=local_tz)


def accept_node(state_path: Path, nn: int, *, kit_root: Path, deps: AcceptDeps) -> AcceptResult:
    """Close node `nn` of the task at `state_path`, as `marina run` would."""

    state_path, kit_root = Path(state_path), Path(kit_root)
    # Confinement (plan stage 3) precedes every read and write of the task.
    try:
        task_dir = task_paths.task_dir_for_state(state_path, kit_root=kit_root)
    except task_paths.TaskPathError as exc:
        return AcceptResult([], "", f"task path refused: {exc}")
    try:
        with run_guard(task_dir, pid_alive=deps.pid_alive):
            return _accept_locked(state_path, nn, kit_root=kit_root, task_dir=task_dir, deps=deps)
    except LockUnavailable as exc:
        return AcceptResult([], "", str(exc))


def _accept_locked(state_path, nn, *, kit_root, task_dir, deps):
    doc = read_state(state_path)
    try:
        a = doc.get_assignment(nn)
    except StateError:
        return AcceptResult([], "", f"nn={nn} does not exist")
    state = a.state
    if state not in _ACCEPTABLE:
        plan = closing.plan_close(a, observed=None, session=None, receipt_exists=None, lint=None,
                                  usage_limit=None, now=doc.task.updated_at)
        return AcceptResult([], state, plan.refusal)
    try:
        handoff_sync.validate_task_paths(state_path, doc, a, kit_root)
        run_files.task_file(task_dir, RUN_LOCK_NAME)
        path = task_paths.validate_task_file(run_files.git_after_path(task_dir, nn), task_dir=task_dir)
    except (handoff_sync.HandoffError, task_paths.TaskPathError) as exc:
        return AcceptResult([], state, f"task path refused: {exc}")
    # The validated canonical files, never a destination built from the state payload.
    receipt = task_dir / Path(a.receipt).name
    handoff = task_dir / Path(a.handoff).name
    # A node past `finished` already had its session observed; only a node
    # still in a session state needs the manager to confirm it ended.
    now, session = doc.task.updated_at, None
    if state in closing.SESSION_STATES:
        refused, session = _session_match(a, deps)
        if refused:
            return AcceptResult([], state, refused)
        if session is not None:
            now = deps.now()
        plan = closing.plan_close(a, observed=None, session=session, receipt_exists=None, lint=None,
                                  usage_limit=None, now=now)
        if plan.refusal:
            return AcceptResult([], state, plan.refusal)

    # Everything that can fail runs before the first write.
    git_after: str | None = None
    if mode_for_role(a.role) == "writer" and not path.exists():
        try:
            git_after = run_files.git_after_text(a, env_mod.envelope_from_doc(doc), deps.git_snapshot)
        except Exception as exc:  # noqa: BLE001 — any snapshot failure refuses before writing
            return AcceptResult([], state, f"git-after not written: {exc}")
    receipt_exists = lint = None
    limit: usage_limit.UsageLimit | None = None
    if state in (*closing.SESSION_STATES, "finished"):
        receipt_exists = receipt.is_file()
    if receipt_exists or state == "receipt_received":
        try:
            lint = receipt_lint.lint_file(receipt, role=a.role, handoff=handoff)
        except OSError as exc:
            return AcceptResult([], state, f"cannot lint the receipt: {exc}")
    if receipt_exists is False or (lint is not None and lint[0]):
        limit = _detect_usage_limit(a, session, deps)
    plan = closing.plan_close(a, observed=None, session=session, receipt_exists=receipt_exists,
                              lint=lint, usage_limit=limit, now=now)
    if plan.refusal:
        return AcceptResult([], state, plan.refusal)
    times = [deps.now() for _ in plan.steps]

    def commit(fresh):
        current = fresh.get_assignment(nn)
        if fresh.task.created_at == doc.task.created_at and current.state in TERMINAL_STATES:
            return AcceptResult([], current.state, None)
        if fresh.task.created_at != doc.task.created_at or current != a or fresh.envelope != doc.envelope:
            return AcceptResult([], current.state, f"nn={nn} changed during acceptance; retry from current state")
        handoff_sync.validate_task_paths(state_path, fresh, current, kit_root)
        # Preserve another publisher's snapshot, and never publish a transition without one.
        if mode_for_role(current.role) == "writer":
            checked = task_paths.validate_task_file(path, task_dir=task_dir)
            if not checked.exists():
                if git_after is None:
                    return AcceptResult([], current.state, "git-after disappeared during acceptance")
                try:
                    atomic_write_text(checked, git_after, within=task_dir)
                except OSError as exc:
                    return AcceptResult([], current.state, f"git-after not written: {exc}")
        for step, at in zip(plan.steps, times, strict=True):
            if step.summary is not None:
                current.receipt_summary = step.summary
            append_event(current, step.to, by=BY, note=step.note, at=at)
            fresh.task.updated_at = at
        return AcceptResult([step.to for step in plan.steps], current.state, None, limit)

    try:
        return update_state(state_path, commit)
    except (StateError, handoff_sync.HandoffError, task_paths.TaskPathError, OSError) as exc:
        return AcceptResult([], state, f"acceptance could not be recorded: {exc}")
