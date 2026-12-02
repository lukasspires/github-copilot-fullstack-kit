"""Shared file paths and snapshot format for Marina runs.

Minimum tested Claude CLI version: 2.1.306 (run metadata).
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from scripts import task_paths
from scripts.locks import RUN_LOCK_NAME, RunLock, atomic_write_text, task_lock
from scripts.marina.envelope import Envelope
from scripts.state import Assignment

LOCK_NAME = RUN_LOCK_NAME
STOP_NAME = ".marina-run.stop"
LOG_NAME = "marina-run.log"
JUDGE_LEDGER = "judge-calls.jsonl"


def task_file(task_dir: Path, name: str) -> Path:
    """`task_dir / name` after confinement; raises `TaskPathError`."""

    return task_paths.validate_task_file(Path(task_dir) / name, task_dir=Path(task_dir))


def live_lock_pid(task_dir: Path, *, pid_alive: Callable[[int], bool] | None = None) -> int | None:
    """The PID of a live run, including legacy metadata."""

    holder = RunLock.holder(task_dir, pid_alive=pid_alive) if pid_alive else RunLock.holder(task_dir)
    return holder.pid if holder.live else None


def git_after_path(task_dir: Path, nn: int) -> Path:
    """Where a writer's `git-after-NN.txt` lives."""

    return Path(task_dir) / f"git-after-{nn:02d}.txt"


def git_after_text(a: Assignment, env: Envelope | None, git_snapshot: Callable[[str], str]) -> str:
    """Concatenate snapshots in envelope target order or, for a manual task, node target order."""

    targets = env.targets if env is not None else a.targets
    return "".join(git_snapshot(target) for target in targets)


def request_stop(state_path: Path, *, expected_run_id: str | None = None) -> bool:
    """Ask a running `marina run` to stop at its next iteration.

    With an expected run ID, the request is conditional on that generation
    still running. Other callers target the generation observed here under L3.
    Raises `TaskPathError` when any task path needed for the request is invalid.
    """

    task_dir = task_paths.validate_explicit_state(state_path).parent
    stop = task_file(task_dir, STOP_NAME)
    with task_lock(task_dir):
        holder = RunLock.holder(task_dir)
        if not holder.live or holder.run_id is None:
            return False
        if expected_run_id is not None and holder.run_id != expected_run_id:
            return False
        atomic_write_text(stop, holder.run_id + "\n", within=task_dir)
    return True
