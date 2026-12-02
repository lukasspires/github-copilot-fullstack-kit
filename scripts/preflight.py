#!/usr/bin/env python3
"""scripts/preflight.py — G2 transition `reserved -> prepared | preparation_failed`.

Runs exactly the P0 checks of docs/analise-scripts-apoio-marina.md
§4.1 for one assignment already recorded as `reserved` in `state.toml`,
then appends the observed transition. Never launches anything.

Minimum tested Claude CLI version: 2.1.267 (optionally lists
`claude agents --json --all`, read-only; skips gracefully, with a note,
when the CLI is not installed — this check is best-effort because the
kit-tooling development environment may not have it).

Runtime write scope: the task's handoff metadata, `--state`'s `state.toml`
and, on success, a `git-before-<NN>.txt` file next to it (all inside
`.agent-state/<project>/tasks/<task>/`) — never `scripts/`, `tests/`, or a
target repository. Plan stage 3: `--state` must be the canonical task's
`state.toml` (scripts/task_paths.py), checked before it is read; every task
file is a direct, non-symlinked file of that directory, including a
`git-before` that does not exist yet. See tests/test_preflight.py::WriteScopeTest for a
real-filesystem demonstration of this.
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime
import re
import shutil
import sys
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts import common, gate, handoff_sync, task_paths
from scripts.locks import atomic_write_text, run_guard
from scripts.state import append_event, read_state, update_state
from scripts.state.model import Assignment, StateDoc, StateError

_SLUG_RE = re.compile(r"^[a-z0-9-]+$")
_BASH_ENTRY_RE = re.compile(r"^Bash\((.*)\)$")


@dataclasses.dataclass
class PreflightResult:
    ok: bool
    reasons: list[str]
    notes: list[str]


def _extract_check_commands(allowlist: list[str]) -> list[str]:
    """Pull the leading executable name out of each granted `Bash(...)` rule.

    E.g. "Bash(cd /x && node --test)" -> ["node"]; "Bash(git status --short)"
    -> ["git"]. Used to check each check executable resolves via `which`
    (docs/analise-scripts-apoio-marina.md §4.1: "cada executável dos
    checks resolve via `command -v`").
    """

    commands: list[str] = []
    for entry in allowlist:
        match = _BASH_ENTRY_RE.match(entry.strip())
        if not match:
            continue
        body = match.group(1)
        for part in re.split(r"&&|;|\|", body):
            tokens = part.strip().split()
            if not tokens:
                continue
            if tokens[0] == "cd":
                continue
            commands.append(tokens[0])
    return commands


def run_preflight(
    state_path: str | Path,
    nn: int,
    *,
    kit_root: str | Path,
    now: datetime.datetime | None = None,
    which: Callable[[str], str | None] = shutil.which,
    list_sessions: Callable[[], list[dict]] = common.list_manager_sessions,
    git_status_diff: Callable[[str], str] = common.git_status_diff,
    read_text: Callable[[Path], str] = lambda p: p.read_text(encoding="utf-8"),
) -> PreflightResult:
    """Run P0 and record `reserved -> prepared | preparation_failed`.

    All I/O boundaries (`which`, `list_sessions`, `git_status_diff`,
    `read_text`) are injectable so tests are deterministic (no reliance on
    the real installed Claude CLI, network, or wall clock).
    """

    now = now or datetime.datetime.now().astimezone()
    kit_root = Path(kit_root)

    # Confinement (plan stage 3) precedes reading the state itself.
    task_dir = handoff_sync.canonical_task_dir(state_path, kit_root)
    state_path, kit_root = task_dir / task_paths.STATE_FILE, task_dir.parents[3]
    with run_guard(task_dir):
        return _preflight_locked(state_path, nn, kit_root=kit_root, task_dir=task_dir, now=now, which=which,
                                 list_sessions=list_sessions, git_status_diff=git_status_diff, read_text=read_text)


def _preflight_locked(state_path, nn, *, kit_root, task_dir, now, which, list_sessions, git_status_diff, read_text):
    reasons: list[str] = []
    notes: list[str] = []
    doc: StateDoc = read_state(state_path)
    assignment: Assignment = doc.get_assignment(nn)
    if assignment.state != "reserved":
        raise StateError(f"nn={nn} is not in state 'reserved' (found {assignment.state!r}); preflight only runs once")

    # This gate precedes every handoff read/write and every state write.
    task_dir = handoff_sync.validate_task_paths(state_path, doc, assignment, kit_root)

    # slug/project format (docs/analise-scripts-apoio-marina.md §4.1).
    if not _SLUG_RE.match(doc.task.slug):
        reasons.append(f"task.slug {doc.task.slug!r} does not match ^[a-z0-9-]+$")
    if not _SLUG_RE.match(doc.task.project):
        reasons.append(f"task.project {doc.task.project!r} does not match ^[a-z0-9-]+$")

    # No symlink escaping .agent-state/<project>/tasks/<task>/.
    if not task_dir.exists():
        reasons.append(f"task directory does not exist: {task_dir}")

    # Handoff identity and human-authored content must be sound; launch
    # metadata is mirrored from state before the node can be prepared.
    # The validated canonical files, never a destination built from the state payload.
    handoff_path = task_dir / Path(assignment.handoff).name
    handoff_text = ""
    profile_path_str = ""
    sync_fields: list[str] = []
    if not handoff_path.is_file():
        reasons.append(f"handoff not found: {handoff_path}")
    else:
        handoff_text = read_text(handoff_path)
        if not handoff_text.strip():
            reasons.append(f"handoff is empty: {handoff_path}")
        else:
            try:
                handoff_sync.validate_location(handoff_path, task_dir)
                profile_path_str = handoff_sync.validate_handoff(handoff_text, assignment, kit_root)
                synchronized, sync_fields = handoff_sync.synchronize(handoff_text, assignment, kit_root)
                if sync_fields:
                    notes.append(f"synchronized handoff fields: {', '.join(sync_fields)}")
            except handoff_sync.HandoffError as exc:
                reasons.append(str(exc))

    # Absolute profile referenced in the handoff exists and is readable.
    if profile_path_str:
        profile_path = Path(profile_path_str)
        if not profile_path.is_file() or not _is_readable(profile_path):
            reasons.append(f"profile referenced in handoff not found or unreadable: {profile_path}")

    # AGENTS.md / CLAUDE.md readable per target, when they exist.
    for target in assignment.targets:
        for fname in ("AGENTS.md", "CLAUDE.md"):
            candidate = Path(target) / fname
            if candidate.exists() and not (candidate.is_file() and _is_readable(candidate)):
                reasons.append(f"{candidate} exists but is not a readable regular file")

    # Receipt directory exists; receipt for this nn does not exist yet.
    receipt_path = task_dir / Path(assignment.receipt).name
    if not receipt_path.parent.exists():
        reasons.append(f"receipt directory does not exist: {receipt_path.parent}")
    if receipt_path.exists():
        reasons.append(f"receipt already exists: {receipt_path}")

    # Each check executable resolves.
    check_commands = sorted(set(_extract_check_commands(assignment.allowlist)))
    missing_commands = [c for c in check_commands if which(c) is None]
    if missing_commands:
        reasons.append(f"check executable(s) not on PATH: {missing_commands}")

    # git-before snapshot (read-only; written only if everything else passed),
    # to a file validated before creation.
    git_before_path: Path | None = None
    try:
        git_before_path = handoff_sync.task_file(task_dir, f"git-before-{nn:02d}.txt")
    except handoff_sync.HandoffError as exc:
        reasons.append(str(exc))
    git_before_parts: list[str] = []
    for target in assignment.targets:
        try:
            git_before_parts.append(git_status_diff(target))
        except common.GitCommandFailed as exc:
            reasons.append(f"failed to capture git status/diff: {exc}")
        except Exception as exc:  # pragma: no cover - defensive, read-only call
            reasons.append(f"failed to capture git status/diff for {target!r} ({type(exc).__name__})")

    sessions, manager_error = gate.collect_sessions(list_sessions)
    gate_result = gate.check_existing_node(state_path, doc, assignment, kit_root=kit_root,
                                           sessions=sessions, manager_error=manager_error)
    reasons.extend(gate_result.reasons)
    notes.extend(gate_result.notes)

    ok = not reasons

    def prepare(fresh: StateDoc) -> None:
        current = fresh.get_assignment(nn)
        if fresh.task.created_at != doc.task.created_at or current != assignment:
            raise StateError(f"nn={nn} changed during preflight; retry from current state")
        handoff_sync.validate_task_paths(state_path, fresh, current, kit_root)
        if (ok or sync_fields) and handoff_path.read_text(encoding="utf-8") != handoff_text:
            raise StateError(f"handoff for nn={nn} changed during preflight")
        if sync_fields:
            handoff_sync.write_atomic(handoff_path, synchronized, task_dir)
        if ok:
            assert git_before_path is not None
            atomic_write_text(git_before_path, "\n".join(git_before_parts) + "\n", within=task_dir)
            current.git_before = str(git_before_path.relative_to(kit_root))
            event_note = f"synchronized: {', '.join(sync_fields)}" if sync_fields else ""
            append_event(current, "prepared", by="preflight", note=event_note, at=now)
        else:
            append_event(current, "preparation_failed", by="preflight", note=reasons[0], at=now)
        fresh.task.updated_at = now

    update_state(state_path, prepare)
    return PreflightResult(ok=ok, reasons=reasons, notes=notes)


def _is_readable(path: Path) -> bool:
    try:
        with path.open("rb"):
            return True
    except OSError:
        return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="preflight", description="G2 transition reserved -> prepared | preparation_failed."
    )
    parser.add_argument("--state", required=True, help="path to state.toml")
    parser.add_argument("--nn", required=True, type=int)
    parser.add_argument("--kit-root", required=True)
    args = parser.parse_args(argv)

    try:
        result = run_preflight(args.state, args.nn, kit_root=args.kit_root)
    except (StateError, handoff_sync.HandoffError, task_paths.TaskPathError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    for note in result.notes:
        print(f"NOTE: {note}")
    if result.ok:
        print(f"PASS nn={args.nn} -> prepared")
        return 0
    print(f"FAIL nn={args.nn} -> preparation_failed")
    for reason in result.reasons:
        print(f"  - {reason}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
