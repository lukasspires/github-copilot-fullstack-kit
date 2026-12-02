#!/usr/bin/env python3
"""scripts/task_paths.py — the canonical task directory and its confinement.

Every operational entry (state CLI, `marina` CLI/MCP, preflight, launch,
accept, run) validates the task files it reads or writes through this
module before touching them:

- `project` and `task` slugs match `^[a-z0-9-]+$`;
- the task directory is exactly
  `<kit_root>/.agent-state/<project>/tasks/<task>`, spelled lexically (no
  `..`, no alternative spelling converted into an authorized one);
- no component below the explicit kit root — `.agent-state`, the project,
  `tasks`, the task directory or the file itself — is a symlink, broken or
  not, even one whose target stays inside the task. An existing directory
  component must be a directory and an existing file a regular file;
- a file that does not exist yet (an output about to be created) is
  validated the same way, never "accepted because it exists".

The kit root itself is the explicit, trusted root: it is made absolute but
its own ancestors are not inspected. Failures raise `TaskPathError`, which
each adapter turns into a readable refusal (no traceback).

This is a static check, not protection against a hostile filesystem racing
the check (locks and transactions are later stages of the plan).

Library only; no runtime writes. Minimum tested Claude CLI version: none
(no native CLI invoked).
"""

from __future__ import annotations

import os
import re
import stat
from pathlib import Path

SLUG_RE = re.compile(r"^[a-z0-9-]+$")
STATE_DIR = ".agent-state"
TASKS_DIR = "tasks"
STATE_FILE = "state.toml"


class TaskPathError(ValueError):
    """A task path is not the canonical, non-aliased one."""


def normalize_target(path: str) -> str:
    """Resolve aliases for target comparisons only."""

    if not isinstance(path, str) or not os.path.isabs(path) or "\0" in path:
        raise TaskPathError("target comparison requires an absolute path")
    return os.path.realpath(path)


def paths_overlap(a: str, b: str) -> bool:
    """Whether either real target directory contains the other."""

    a, b = normalize_target(a), normalize_target(b)
    return os.path.commonpath((a, b)) in (a, b)


def validate_slug(label: str, value: object) -> str:
    if not isinstance(value, str) or not SLUG_RE.fullmatch(value):
        raise TaskPathError(f"{label} must match ^[a-z0-9-]+$, got {value!r}")
    return value


def _explicit_root(kit_root: str | Path) -> Path:
    if not str(kit_root):
        raise TaskPathError("kit root is empty")
    return Path(os.path.abspath(kit_root))


def _lexical_absolute(path: str | Path) -> Path:
    """`path` made absolute without collapsing `..` or following links."""

    path = Path(path)
    return path if path.is_absolute() else Path.cwd() / path


def _inspect(path: Path, *, directory: bool, label: str) -> bool:
    """True when `path` exists as the expected kind; False when absent; raise otherwise."""

    try:
        mode = os.lstat(path).st_mode
    except FileNotFoundError:
        return False
    except NotADirectoryError as exc:
        raise TaskPathError(f"{label} has a non-directory ancestor: {path}") from exc
    except OSError as exc:
        raise TaskPathError(f"cannot inspect {label} {path}: {exc.strerror or type(exc).__name__}") from exc
    if stat.S_ISLNK(mode):
        raise TaskPathError(f"{label} is a symlink, refusing it: {path}")
    if directory and not stat.S_ISDIR(mode):
        raise TaskPathError(f"{label} is not a directory: {path}")
    if not directory and not stat.S_ISREG(mode):
        raise TaskPathError(f"{label} is not a regular file: {path}")
    return True


def _walk(root: Path, components: list[tuple[str, str]]) -> Path:
    current, present = root, True
    for name, label in components:
        current = current / name
        if present:
            present = _inspect(current, directory=True, label=label)
    return current


def project_directory(kit_root: str | Path, project: str) -> Path:
    """`<kit_root>/.agent-state/<project>`, checked for symlinked components (may not exist)."""

    validate_slug("project", project)
    return _walk(_explicit_root(kit_root), [(STATE_DIR, STATE_DIR), (project, "project directory")])


def state_directory(kit_root: str | Path) -> Path:
    """The checked `<kit_root>/.agent-state` directory, which may be absent."""

    return _walk(_explicit_root(kit_root), [(STATE_DIR, STATE_DIR)])


def tasks_directory(kit_root: str | Path, project: str) -> Path:
    """The checked directory that holds the managed tasks of `project`."""

    validate_slug("project", project)
    return _walk(_explicit_root(kit_root), [(STATE_DIR, STATE_DIR), (project, "project directory"),
                                          (TASKS_DIR, "tasks directory")])


def state_candidates(tasks_dir: Path) -> list[Path]:
    """List possible state paths in a checked tasks directory, without traversing its children."""

    try:
        children = sorted(tasks_dir.iterdir())
    except FileNotFoundError:
        return []
    return [child / STATE_FILE for child in children if child.is_symlink() or child.is_dir()]


def task_directory(kit_root: str | Path, project: str, task: str) -> Path:
    """`<kit_root>/.agent-state/<project>/tasks/<task>`, checked for symlinked components (may not exist)."""

    validate_slug("project", project)
    validate_slug("task", task)
    return _walk(_explicit_root(kit_root), [
        (STATE_DIR, STATE_DIR), (project, "project directory"), (TASKS_DIR, "tasks directory"),
        (task, "task directory"),
    ])


def validate_task_file(path: str | Path, *, task_dir: Path) -> Path:
    """`path` when it is a direct, non-aliased file of `task_dir` (existing or not yet created).

    `task_dir` must come from `task_directory`/`task_dir_for_state`, which
    checked its ancestors; this checks the directory itself and the leaf.
    """

    task_dir = Path(task_dir)
    candidate = _lexical_absolute(path)
    if candidate.name in ("", ".", "..") or candidate.parent != task_dir:
        raise TaskPathError(f"{candidate} is not a file of the task directory {task_dir}")
    _inspect(task_dir, directory=True, label="task directory")
    _inspect(candidate, directory=False, label=f"task file {candidate.name}")
    return candidate


def validate_relative_task_file(relative: str, *, task_dir: Path) -> Path:
    """A regular file (or absent path) below the task, using real subdirectories only."""

    parts = relative.split(os.sep)
    if "\0" in relative or any(part in ("", ".", "..") for part in parts):
        raise TaskPathError(f"task file must use a canonical relative path: {relative!r}")
    task_dir = _lexical_absolute(task_dir)
    _inspect(task_dir, directory=True, label="task directory")
    directory = _walk(task_dir, [(part, "task subdirectory") for part in parts[:-1]])
    candidate = directory / parts[-1]
    _inspect(candidate, directory=False, label="task file")
    return candidate


def task_state_path(kit_root: str | Path, project: str, task: str) -> Path:
    """The canonical `state.toml` of `project`/`task` (validated, may not exist)."""

    task_dir = task_directory(kit_root, project, task)
    return validate_task_file(task_dir / STATE_FILE, task_dir=task_dir)


def task_dir_for_state(state_path: str | Path, *, kit_root: str | Path) -> Path:
    """The task directory of an explicit `state_path`, which must be its canonical `state.toml`.

    `state_path` must spell `<kit_root>/.agent-state/<project>/tasks/<task>/state.toml`
    under the explicit kit root, as given or with its links resolved; any
    other spelling is refused, not normalized into an authorized one.
    """

    candidate = _lexical_absolute(state_path)
    given = _explicit_root(kit_root)
    for root in dict.fromkeys((given, Path(os.path.realpath(given)))):
        try:
            parts = candidate.relative_to(root / STATE_DIR).parts
        except ValueError:
            continue
        if len(parts) == 4 and parts[1] == TASKS_DIR and parts[3] == STATE_FILE:
            task_dir = task_directory(root, parts[0], parts[2])
            validate_task_file(candidate, task_dir=task_dir)
            return task_dir
    raise TaskPathError(
        f"state path is not <kit_root>/{STATE_DIR}/<project>/{TASKS_DIR}/<task>/{STATE_FILE}: {candidate}"
    )


def validate_identity(task_dir: Path, *, project: str, task: str) -> None:
    """Refuse a state document whose `[task]` names another task than its directory."""

    task_dir = Path(task_dir)
    if (task_dir.parent.parent.name, task_dir.name) != (project, task):
        raise TaskPathError(
            f"state names {project}/{task} but lives in {task_dir.parent.parent.name}/{task_dir.name}"
        )


def validate_explicit_state(state_path: str | Path) -> Path:
    """Check a `--state` given to a utility CLI before it is read or written.

    A path shaped like `<root>/.agent-state/<project>/tasks/<task>/state.toml`
    is a managed task and gets the full canonical check, with `<root>` as the
    explicit kit root. Any other path (a test fixture, an explicit scratch
    file) keeps working, but its file and its directory may not be symlinks.
    Returns the lexical absolute path.
    """

    candidate = _lexical_absolute(state_path)
    if ".." in candidate.parts:
        raise TaskPathError(f"state path must not contain '..': {candidate}")
    parts = candidate.parts
    if STATE_DIR in parts:
        index = len(parts) - 1 - parts[::-1].index(STATE_DIR)
        task_dir_for_state(candidate, kit_root=Path(*parts[:index]))
        return candidate
    return validate_task_file(candidate, task_dir=candidate.parent)
