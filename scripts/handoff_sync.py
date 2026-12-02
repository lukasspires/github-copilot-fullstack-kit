#!/usr/bin/env python3
"""Validate a Claude handoff and mirror assignment launch metadata into it.

Library only; runtime writes are confined to the selected task directory.
Minimum tested Claude CLI version: none (no native CLI invoked).
"""

from __future__ import annotations

import re
from pathlib import Path

from scripts import task_paths
from scripts.locks import atomic_write_text
from scripts.state.model import Assignment, StateDoc


class HandoffError(ValueError):
    """A handoff cannot safely be prepared or launched."""


def canonical_task_dir(state_path: str | Path, kit_root: str | Path) -> Path:
    """The task directory of `state_path`, checked before the state is read (HandoffError otherwise)."""

    try:
        return task_paths.task_dir_for_state(state_path, kit_root=kit_root)
    except task_paths.TaskPathError as exc:
        raise HandoffError(f"state path is outside its canonical task location: {exc}") from exc


def task_file(task_dir: Path, name: str) -> Path:
    """`task_dir / name` after confinement (HandoffError otherwise)."""

    try:
        return task_paths.validate_task_file(Path(task_dir) / name, task_dir=Path(task_dir))
    except task_paths.TaskPathError as exc:
        raise HandoffError(f"task file refused: {exc}") from exc


def validate_task_document(state_path: str | Path, doc: StateDoc, kit_root: str | Path) -> Path:
    """The task directory, once `doc` names that task and its journal is that directory's `checkpoint.md`.

    `add_assignment` derives every new node's handoff and receipt from the
    journal's directory, so a journal elsewhere would redirect them.
    """

    task_dir = canonical_task_dir(state_path, kit_root)
    try:
        task_paths.validate_identity(task_dir, project=doc.task.project, task=doc.task.slug)
    except task_paths.TaskPathError as exc:
        raise HandoffError(f"state path is outside its canonical task location: {exc}") from exc
    journal = task_dir.parents[3] / doc.task.journal
    if journal != task_dir / "checkpoint.md":
        raise HandoffError(f"journal path is outside its canonical task location: {journal}")
    try:
        task_paths.validate_task_file(journal, task_dir=task_dir)
    except task_paths.TaskPathError as exc:
        raise HandoffError(f"journal path is outside its canonical task location: {exc}") from exc
    return task_dir


def validate_task_paths(state_path: str | Path, doc: StateDoc, assignment: Assignment, kit_root: Path) -> Path:
    """Require every task file to occupy its canonical, non-aliased location (scripts/task_paths.py).

    The state path decides the task directory; the document must name that
    same task, and the journal, handoff and receipt recorded in it must be
    exactly the canonical files of that directory — never a destination
    taken from the state payload.
    """

    task_dir = validate_task_document(state_path, doc, kit_root)
    root = task_dir.parents[3]
    expected = {
        "handoff": task_dir / f"{assignment.nn:02d}-{assignment.role}-handoff.md",
        "receipt": task_dir / f"{assignment.nn:02d}-{assignment.role}-receipt.md",
    }
    paths = {
        "handoff": root / assignment.handoff,
        "receipt": root / assignment.receipt,
    }
    for field, path in paths.items():
        if path != expected[field]:
            raise HandoffError(f"{field} path is outside its canonical task location: {path}")
        try:
            task_paths.validate_task_file(path, task_dir=task_dir)
        except task_paths.TaskPathError as exc:
            raise HandoffError(f"{field} path is outside its canonical task location: {exc}") from exc
    return task_dir


_TITLE = re.compile(r"^#\s*(.+?)\s+—\s+(.+?)\s+—\s+(\d+)\s+—\s+(.+?)\s*$", re.MULTILINE)
_HEADING = re.compile(r"^##\s+(.+?)\s*$", re.MULTILINE)
_ROOT_LINE = re.compile(r"(?i)^[ \t]*[-*][ \t]*(?:\*\*)?[^\n:]*target_root[^\n:]*:.*(?:\r?\n|$)", re.MULTILINE)
_ALLOW_LINE = re.compile(r"(?i)^[ \t]*(?:[-*][ \t]*)?(?:\*\*)?Granted allowlist(?:\*\*)?:.*(?:\r?\n|$)", re.MULTILINE)
_ALLOW_BULLET = re.compile(
    r"^[ \t]*[-*][ \t]+`(?:[A-Z][A-Za-z0-9_.]*|mcp__[A-Za-z0-9_.]+)"
    r"(?:\([^`\r\n]*\))?`[ \t]*(?:\r?\n|$)"
)
# A backticked absolute path may contain spaces (a kit under "meu kit — ação/"); a bare one may not.
_FIELD_PATH = re.compile(r"`(/[^`\r\n]+)`|(/[^\s`]+)")
_BROAD_BASH = re.compile(r"^Bash(?:\(\s*\*\s*\))?$", re.IGNORECASE)


def _field_path(line: str | None) -> str:
    match = _FIELD_PATH.search(line or "")
    return (match.group(1) or match.group(2)) if match else ""


def _section(text: str, heading: str) -> tuple[int, int, str] | None:
    headings = list(_HEADING.finditer(text))
    for i, match in enumerate(headings):
        if match.group(1).strip().lower() == heading.lower():
            end = headings[i + 1].start() if i + 1 < len(headings) else len(text)
            return match.end(), end, text[match.end():end]
    return None


def _line_value(body: str, field: str) -> str | None:
    pattern = re.compile(rf"(?im)^[ \t]*[-*][ \t]*(?:\*\*)?{re.escape(field)}[^\n:]*:[ \t]*(?:\*\*)?[ \t]*(.*?)[ \t]*$")
    match = pattern.search(body)
    return match.group(1).strip() if match else None


def validate_handoff(text: str, assignment: Assignment, kit_root: Path) -> str:
    """Validate identity and required human-authored content; return profile."""

    title = _TITLE.search(text)
    if not title or (title.group(1), title.group(2), int(title.group(3)), title.group(4)) != (
        assignment.title.split(" — ")[0], assignment.role, assignment.nn, assignment.type
    ) or title.group(0).removeprefix("# ").strip() != assignment.title:
        raise HandoffError("handoff title is missing or inconsistent with state")

    role_section = _section(text, "Role and profile")
    if role_section is None:
        raise HandoffError("handoff role/profile section is missing")
    role = _line_value(role_section[2], "Role")
    if role != assignment.role:
        raise HandoffError("handoff role is missing or inconsistent with state")
    profile = _field_path(_line_value(role_section[2], "Absolute profile"))
    if profile != str(kit_root / ".claude" / "agents" / f"{assignment.role}.md"):
        raise HandoffError("handoff absolute profile is missing or inconsistent with role")

    for heading in ("Objective", "Write scope", "Acceptance criteria"):
        section = _section(text, heading)
        if section is None or not re.search(r"\w", section[2]):
            raise HandoffError(f"handoff {heading.lower()} is missing or empty")

    metadata = _section(text, "Assignment metadata")
    if metadata is None:
        raise HandoffError("handoff assignment metadata section is missing")
    if _field_path(_line_value(metadata[2], "Receipt path")) != str(kit_root / assignment.receipt):
        raise HandoffError("handoff receipt path is missing or inconsistent with state")

    roots = _section(text, "Roots")
    if roots is not None:
        root_line = _line_value(roots[2], "kit_root")
        if root_line is None:
            # Also accept the legacy combined `kit_root / target_root` label.
            root_line = _line_value(roots[2], "kit_root / target_root")
        if _field_path(root_line) != str(kit_root):
            raise HandoffError("handoff kit_root is missing or inconsistent with state")
    return profile


def validate_launch_metadata(assignment: Assignment) -> None:
    if not assignment.targets or any(not Path(target).is_absolute() for target in assignment.targets):
        raise HandoffError("assignment targets must be nonempty absolute paths")
    if not assignment.allowlist or any(not entry.strip() or _BROAD_BASH.fullmatch(entry.strip()) for entry in assignment.allowlist):
        raise HandoffError("assignment allowlist is empty or contains bare/wildcard Bash")


def synchronize(text: str, assignment: Assignment, kit_root: Path) -> tuple[str, list[str]]:
    """Change only target-root lines and granted-allowlist metadata."""

    validate_launch_metadata(assignment)
    changed: list[str] = []
    newline = "\r\n" if "\r\n" in text else "\n"

    roots = _section(text, "Roots")
    if roots is None:
        role_section = _section(text, "Role and profile")
        if role_section is None:
            raise HandoffError("handoff role/profile section is missing")
        insertion = (f"## Roots{newline}{newline}- **kit_root:** `{kit_root}`{newline}"
                     + "".join(f"- **target_root:** `{target}`{newline}" for target in assignment.targets)
                     + newline)
        text = text[:role_section[1]] + insertion + text[role_section[1]:]
        changed.append("target_root")
        roots = _section(text, "Roots")
        assert roots is not None
    start, end, body = roots
    # A legacy combined kit_root / target_root line is split to retain its
    # kit root while replacing the target-root part.
    def remove_target(match: re.Match[str]) -> str:
        line = match.group(0)
        if "kit_root" in line.lower():
            return re.sub(r"(?i)\s*/\s*target_root", "", line)
        return ""

    lines = body.splitlines(keepends=True)
    target_indexes = [i for i, line in enumerate(lines) if _ROOT_LINE.fullmatch(line)]
    canonical_targets = [f"- **target_root:** `{target}`{newline}" for target in assignment.targets]
    if target_indexes:
        first = target_indexes[0]
        new_lines = []
        for i, line in enumerate(lines):
            if i == first:
                if "kit_root" in line.lower():
                    new_lines.append(remove_target(re.match(r".*", line, re.DOTALL)))
                new_lines.extend(canonical_targets)
            elif i not in target_indexes:
                new_lines.append(line)
        new_body = "".join(new_lines)
    else:
        # Insert before the separator blank line; all unrelated bytes stay put.
        insert_at = len(body.rstrip("\r\n"))
        separator = "" if insert_at == 0 or body[:insert_at].endswith(newline) else newline
        new_body = body[:insert_at] + separator + "".join(canonical_targets) + body[insert_at:]
    if new_body != body:
        text = text[:start] + new_body + text[end:]
        if "target_root" not in changed:
            changed.append("target_root")

    metadata = _section(text, "Assignment metadata")
    if metadata is None:
        raise HandoffError("handoff Assignment metadata section is missing")
    start, end, body = metadata
    canonical_allow = "- **Granted allowlist:** " + " ".join(f"`{entry}`" for entry in assignment.allowlist) + newline
    matches = list(_ALLOW_LINE.finditer(body))
    if matches:
        # Keep the first label's position, but remove every recognized label
        # and its directly attached legacy tool-entry list.
        parts = []
        cursor = 0
        for index, match in enumerate(matches):
            parts.append(body[cursor:match.start()])
            if index == 0:
                parts.append(canonical_allow)
            cursor = match.end()
            for line in body[cursor:].splitlines(keepends=True):
                if not _ALLOW_BULLET.fullmatch(line):
                    break
                cursor += len(line)
        parts.append(body[cursor:])
        new_body = "".join(parts)
    else:
        new_body = body.rstrip("\r\n") + newline + canonical_allow + newline
    if new_body != body:
        text = text[:start] + new_body + text[end:]
        changed.append("Granted allowlist")
    return text, changed


def write_atomic(path: Path, text: str, task_dir: Path) -> None:
    path = validate_location(path, task_dir)
    atomic_write_text(path, text, within=task_dir)


def validate_location(path: Path, task_dir: Path) -> Path:
    """`path` when it is a direct, non-aliased file of `task_dir` (scripts/task_paths.py)."""

    try:
        return task_paths.validate_task_file(path, task_dir=Path(task_dir))
    except task_paths.TaskPathError as exc:
        raise HandoffError(f"handoff path is outside the task directory: {exc}") from exc
