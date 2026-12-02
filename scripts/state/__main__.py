#!/usr/bin/env python3
"""scripts/state/__main__.py — `state init` / `state add` / `state set` /
`state next-nn`.

Run as `python3 -m scripts.state <command> ...` from kit_root.

Minimum tested Claude CLI version: 2.1.306 (read-only manager inventory
for managed, native reservations).

Writes the `state.toml` file passed via `--state` and its task locks (runtime write
scope: `.agent-state/<project>/tasks/<task>/`, never `scripts/`, `tests/`
or a target repository).

Before reading or writing, `--state` goes through
`task_paths.validate_explicit_state` (plan stage 3): a path shaped like
`<kit>/.agent-state/<project>/tasks/<task>/state.toml` must be that task's
canonical, non-symlinked file and its `[task]` must name the same task; any
other explicit path (a fixture or scratch file) keeps working unless the
file or its directory is a symlink.
"""

from __future__ import annotations

import argparse
import datetime
import sys
from pathlib import Path

from scripts import admission, common, gate, locks, task_paths

from . import StateError, add_assignment, create_state, init_state, next_nn, read_state, set_state, update_state


def _checked(state: str) -> Path:
    """The `--state` path after confinement; raises `TaskPathError` before any I/O on it."""

    return task_paths.validate_explicit_state(state)


def _check_identity(path: Path, *, project: str, task: str) -> None:
    if task_paths.STATE_DIR in path.parts:
        task_paths.validate_identity(path.parent, project=project, task=task)


def _read_checked(state: str) -> tuple[Path, object]:
    path = _checked(state)
    doc = read_state(path)
    _check_identity(path, project=doc.task.project, task=doc.task.slug)
    return path, doc


def _parse_at(value: str | None) -> datetime.datetime | None:
    if value is None:
        return None
    return datetime.datetime.fromisoformat(value)


def cmd_init(args: argparse.Namespace) -> int:
    path = _checked(args.state)
    _check_identity(path, project=args.project, task=args.slug)
    doc = init_state(
        args.state,
        project=args.project,
        slug=args.slug,
        title=args.title,
        kit_root=args.kit_root,
        targets=args.target,
        phase=args.phase,
        at=_parse_at(args.at),
    )
    with locks.run_guard(path.parent):
        create_state(path, doc)
    print(f"initialized {args.state} (project={args.project}, slug={args.slug})")
    return 0


def cmd_add(args: argparse.Namespace) -> int:
    path = _checked(args.state)
    at = _parse_at(args.at) or datetime.datetime.now().astimezone()

    if task_paths.STATE_DIR in path.parts:
        sessions, manager_error = gate.collect_sessions(common.list_manager_sessions)
        result = admission.admit_node(
            path, kit_root=path.parents[4], role=args.role, type_=args.type, edge=args.edge,
            predecessor=args.predecessor, targets=args.target, allowlist=args.allowlist or [],
            sessions=sessions, manager_error=manager_error, platform=args.platform, reason=args.reason,
            git_diff_acknowledged=args.git_diff_acknowledged, user_decided=args.user_decided,
            by="marina", note=args.note, at=at,
        )
        if not result.allowed:
            raise StateError("; ".join(result.reasons))
        print(result.assignment.nn)
        return 0

    def mutate(doc):
        return add_assignment(
            doc,
            role=args.role,
            type_=args.type,
            edge=args.edge,
            predecessor=args.predecessor,
            targets=args.target,
            platform=args.platform,
            reason=args.reason,
            allowlist=args.allowlist,
            note=args.note,
            at=at,
        )

    with locks.run_guard(path.parent):
        assignment = update_state(path, mutate)
    print(assignment.nn)
    return 0


def cmd_set(args: argparse.Namespace) -> int:
    path = _checked(args.state)
    at = _parse_at(args.at)
    with locks.run_guard(path.parent):
        update_state(path, lambda doc: set_state(doc, args.nn, args.to, by=args.by, note=args.note, at=at))
    print(f"nn={args.nn} -> {args.to}")
    return 0


def cmd_next_nn(args: argparse.Namespace) -> int:
    _, doc = _read_checked(args.state)
    print(next_nn(doc))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -m scripts.state",
        description="schema-v0 state.toml operations (stdlib only; no target-repository writes).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    init_p = sub.add_parser("init", help="bootstrap a brand-new task's state.toml [task] header")
    init_p.add_argument("--state", required=True, help="path to the new state.toml (must not already exist)")
    init_p.add_argument("--project", required=True)
    init_p.add_argument("--slug", required=True)
    init_p.add_argument("--title", required=True)
    init_p.add_argument("--kit-root", required=True, dest="kit_root")
    init_p.add_argument("--target", action="append", required=True, help="repeat per target_root")
    init_p.add_argument("--phase", default="intake")
    init_p.add_argument("--at", default=None, help="ISO 8601 timestamp override (tests only)")
    init_p.set_defaults(func=cmd_init)

    add_p = sub.add_parser("add", help="reserve a new assignment node (G3, judgment fields)")
    add_p.add_argument("--state", required=True, help="path to state.toml")
    add_p.add_argument("--role", required=True)
    add_p.add_argument("--type", required=True, dest="type")
    add_p.add_argument("--edge", required=True)
    add_p.add_argument("--predecessor", required=True, type=int)
    add_p.add_argument("--target", action="append", required=True, help="repeat per target_root")
    add_p.add_argument("--platform", default="claude", choices=("claude", "unavailable"))
    add_p.add_argument("--reason", default="", help="required when platform=unavailable")
    add_p.add_argument("--allowlist", action="append", default=None, help="repeat per granted Bash(...) rule")
    add_p.add_argument("--note", default="")
    add_p.add_argument("--git-diff-acknowledged", action="store_true")
    add_p.add_argument("--user-decided", action="store_true")
    add_p.add_argument("--at", default=None, help="ISO 8601 timestamp override (tests only)")
    add_p.set_defaults(func=cmd_add)

    set_p = sub.add_parser("set", help="record a marina judgment (or observed) G2 transition")
    set_p.add_argument("--state", required=True)
    set_p.add_argument("--nn", required=True, type=int)
    set_p.add_argument("--to", required=True)
    set_p.add_argument("--by", default="marina")
    set_p.add_argument("--note", default="")
    set_p.add_argument("--at", default=None)
    set_p.set_defaults(func=cmd_set)

    nn_p = sub.add_parser("next-nn", help="print the next free nn for a task")
    nn_p.add_argument("--state", required=True)
    nn_p.set_defaults(func=cmd_next_nn)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except (StateError, task_paths.TaskPathError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
