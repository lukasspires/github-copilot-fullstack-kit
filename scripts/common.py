"""scripts/common.py — shared helpers for the kit's coordination tooling.

Library only, no `__main__` guard: does not declare a "Minimum tested
Claude CLI version" header, consistent with every other library-only
module under scripts/ (kit_lint.check_cli_versions only enforces that
header on scripts with a `__main__` guard). The native-manager call this
module wraps (`claude agents --json --all`) is exercised, and its CLI
version constraint enforced, from the entry-point script that actually
invokes it.

Stdlib only. No network. Git usage is read-only (status/diff). Never
responds to a native approval prompt; callers must print `claude attach
<id>` for the human instead.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Callable, Iterable

# --------------------------------------------------------------------------
# Secret heuristic (deliberately simple; see docs/analise-scripts-apoio-
# coordenacao.md 4.5 "heurística simples" and plan §5 invariant 8).
# --------------------------------------------------------------------------

_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bgh[opusr]_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"),
    re.compile(
        r"(?i)\b(api[_-]?key|secret|password|passwd|token)\b\s*[:=]\s*"
        r"['\"]?[A-Za-z0-9/_.+=-]{8,}"
    ),
)


def looks_like_secret(text: str) -> bool:
    """Best-effort, deliberately simple secret heuristic.

    Not a substitute for a real secret scanner; catches the obvious
    patterns (private key headers, common cloud/token prefixes, and
    `key: value`/`key=value` assignments naming a credential).
    """

    return any(pattern.search(text) for pattern in _SECRET_PATTERNS)


# --------------------------------------------------------------------------
# Handoff/receipt text helpers.
# --------------------------------------------------------------------------


_PROFILE_PATH_AFTER_WORD_RE = re.compile(r"`(/[^`\r\n]+)`|(?:^|(?<=[\s`\"'(]))(/[^\s`\"')]+)")


def extract_profile_path(text: str) -> str | None:
    """Find the first absolute path following the word "profile" on a line.

    Handles both the current handoff template
    (``**Absolute profile (read explicitly):** `/abs/path` ``) and the
    older ad hoc format (``Profile: /abs/path``), and the receipt field
    (``- **profile_read:** /abs/path``).

    Scoped to *after* the "profile" match on each candidate line, and
    requires the path-like token to start at a natural boundary
    (preceded by whitespace, a backtick/quote, an opening paren, or the
    start of that scan window) rather than matching the first `/`
    anywhere on the line. This avoids two real false positives seen in
    this kit's own handoffs: a `/`-containing word earlier in the same
    line before "profile" is ever mentioned (e.g. "prints/executes ...
    profile"), and a `/`-containing word appearing *after* "profile" but
    embedded mid-word rather than starting a real path (e.g. "agent
    profile parsing/parity"). A line mentioning "profile" with no
    boundary-anchored absolute path following it is skipped rather than
    treated as a match, so the scan continues to the next candidate
    line.
    """

    for line in text.splitlines():
        lower = line.lower()
        idx = lower.find("profile")
        if idx == -1:
            continue
        match = _PROFILE_PATH_AFTER_WORD_RE.search(line[idx:])
        if match:
            return match.group(1) or match.group(2)
    return None


_RISK_HEADING_RE = re.compile(
    r"^#{2,3}\s*RISK\s+\d+\s*(?:\([^)]*\))?\s*:\s*(.+)$", re.MULTILINE | re.IGNORECASE
)
_SEVERITY_SUFFIX_RE = re.compile(r"\(severity:[^)]*\)\s*$", re.IGNORECASE)
# Punctuation is replaced with a space, except hyphens: compound words like
# "visible-session" stay hyphenated in risks_digest (matches the fixture).
_NON_WORD_RE = re.compile(r"[^\w\s-]", re.UNICODE)
_WHITESPACE_RE = re.compile(r"\s+")


def find_risk_titles(text: str) -> list[str]:
    """Return raw (un-normalized) ``### RISK n: <title>`` headings, in order.

    Also matches ``### RISK n (annotation): <title>`` — an optional
    parenthetical between the risk number and the colon (e.g. a severity
    or provenance note such as ``(carried forward, endorsed)``), which
    real receipts throughout this project commonly write. The
    parenthetical itself is excluded from the captured title group; only
    the text after the real colon is returned (tooling-gaps-fix Finding
    4: the stricter, colon-immediately-after-the-number regex silently
    produced an empty `risks_digest` for every receipt using this shape,
    with no parse error).
    """

    return [m.group(1) for m in _RISK_HEADING_RE.finditer(text)]


def normalize_risk_title(raw_title: str) -> str:
    """Normalize a risk heading into the short title form used in `risks_digest`.

    Strips a trailing "(Severity: ...)" annotation, replaces punctuation
    with spaces, collapses whitespace, and lowercases — e.g.
    "Worktree.bgIsolation Setting Not Yet Validated in Practice
    (Severity: Medium)" -> "worktree bgisolation setting not yet
    validated in practice".
    """

    s = _SEVERITY_SUFFIX_RE.sub("", raw_title)
    s = _NON_WORD_RE.sub(" ", s)
    s = _WHITESPACE_RE.sub(" ", s).strip().lower()
    return s


# --------------------------------------------------------------------------
# Git (read-only only: status, diff, rev-parse).
# --------------------------------------------------------------------------


class GitCommandFailed(RuntimeError):
    """Git evidence could not be captured reliably."""


def _git_failure(args: list[str], target: str, reason: str) -> GitCommandFailed:
    return GitCommandFailed(f"git {' '.join(args)} failed in {target!r} ({reason})")


def _run_git_checked(args: list[str], *, cwd: str, timeout: int) -> bytes:
    proc = subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        timeout=timeout,
        check=False,
    )
    if proc.returncode != 0:
        raise _git_failure(args, cwd, f"exit {proc.returncode}")
    return proc.stdout


def _git_output(args: list[str], target: str, timeout: int, runner: Callable[..., str | bytes]) -> bytes:
    try:
        output = runner(args, cwd=target, timeout=timeout)
        # Existing injected runners may still supply text.
        return output.encode("utf-8") if isinstance(output, str) else output
    except subprocess.TimeoutExpired:
        raise _git_failure(args, target, f"timed out after {timeout}s") from None
    except subprocess.CalledProcessError as exc:
        raise _git_failure(args, target, f"exit {exc.returncode}") from None
    except OSError as exc:
        raise _git_failure(args, target, f"could not run command, errno {exc.errno}") from None
    except UnicodeError:
        raise _git_failure(args, target, "invalid UTF-8 output") from None


def _git_text(
    args: list[str], target: str, timeout: int, runner: Callable[..., str | bytes],
    *, escape_path_bytes: bool = False,
) -> str:
    output = _git_output(args, target, timeout, runner)
    try:
        text = output.decode("utf-8")
    except UnicodeDecodeError:
        if escape_path_bytes:
            # core.quotePath=false can expose raw path bytes in status and stat.
            payload = json.dumps(output.decode("utf-8", "surrogateescape"))
            return "# Git output is a JSON string (parse, then encode UTF-8 with surrogateescape)\n" + payload + "\n"
        raise _git_failure(args, target, "invalid UTF-8 output") from None
    # Match the previous text-mode line endings for human-readable Git output.
    return text.replace("\r\n", "\n").replace("\r", "\n")


_GIT_PATH_ESCAPES = "# Git paths from porcelain -z are JSON strings (parse, then encode UTF-8 with surrogateescape)\n"


def _git_status_entries(
    target: str, timeout: int, runner: Callable[..., str | bytes],
) -> tuple[list[tuple[str, str]], bool]:
    """Split porcelain metadata from paths, including rename/copy source records."""

    args = ["status", "--porcelain=v1", "-z", "--untracked-files=all"]
    output = _git_output(args, target, timeout, runner)
    entries = []
    source_path = False
    for entry in filter(None, output.split(b"\0")):
        if source_path:
            entries.append(("", entry.decode("utf-8", "surrogateescape")))
            source_path = False
            continue
        try:
            prefix = entry[:3].decode("utf-8")
        except UnicodeDecodeError:
            raise _git_failure(args, target, "invalid UTF-8 output") from None
        entries.append((prefix, entry[3:].decode("utf-8", "surrogateescape")))
        source_path = any(code in "RC" for code in prefix[:2])
    escaped = any(re.search("[\udc80-\udcff]", path) for _, path in entries)
    return entries, escaped


def _untracked_paths(entries: list[tuple[str, str]]) -> list[str]:
    return sorted(path for prefix, path in entries if prefix == "?? ")


def _hash_untracked(target: str, name: str, read_bytes: Callable[[Path], bytes] | None) -> str:
    path = Path(target) / os.fsdecode(name.encode("utf-8", "surrogateescape"))
    if read_bytes is not None:
        return hashlib.sha256(read_bytes(path)).hexdigest()
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
        # The open descriptor can still be read after the path is deleted.
        path.stat()
    return digest.hexdigest()


def git_status_diff(
    target: str,
    *,
    timeout: int = 15,
    runner: Callable[..., str | bytes] = _run_git_checked,
    read_bytes: Callable[[Path], bytes] | None = None,
) -> str:
    """Read-only `git status --short --untracked-files=all` + `git diff --stat` for one target.

    Format matches the kit's existing `git-before-NN.txt` convention; untracked
    files are listed one by one, like `git_snapshot`, so the two compare line by
    line. It is followed
    by the sha256 of each untracked file in `git_snapshot`'s format, so a
    reviewer can compare it with `git-after-NN.txt` (F6 acceptance A7). An
    unreadable file is listed as `unreadable`, never skipped silently.
    """

    status = _git_text(
        ["status", "--short", "--untracked-files=all"], target, timeout, runner, escape_path_bytes=True,
    )
    diff_stat = _git_text(["diff", "--stat"], target, timeout, runner, escape_path_bytes=True)
    entries, escaped = _git_status_entries(target, timeout, runner)
    display_path = json.dumps if escaped else str
    hashes = []
    for path in _untracked_paths(entries):
        try:
            digest = _hash_untracked(target, path, read_bytes)
        except OSError:
            digest = "unreadable"
        hashes.append(f"{digest}  {display_path(path)}\n")
    return (
        (_GIT_PATH_ESCAPES if escaped else "")
        + f"# git status --short --untracked-files=all\n{status}\n# git diff --stat\n{diff_stat}# untracked sha256\n"
        + "".join(hashes)
    )


def git_snapshot(
    target: str,
    *,
    timeout: int = 15,
    runner: Callable[..., str | bytes] = _run_git_checked,
    read_bytes: Callable[[Path], bytes] | None = None,
) -> str:
    """Read-only snapshot that changes whenever tracked or untracked content does.

    Stronger than `git_status_diff` (whose `--stat` can match two different
    diffs): status with every untracked file, the sha256 of the full binary
    diff against HEAD, and the sha256 of each untracked file's bytes. Used by
    `marina run`'s Git gate between writers (F4 plan, decision 4). `-z`
    keeps paths unquoted (accented names included), and a failing git
    command or unreadable untracked file raises `GitCommandFailed`.
    """

    entries, escaped = _git_status_entries(target, timeout, runner)
    display_path = json.dumps if escaped else str
    diff = _git_output(["diff", "HEAD", "--binary"], target, timeout, runner)
    hashes = []
    for path in _untracked_paths(entries):
        try:
            digest = _hash_untracked(target, path, read_bytes)
        except OSError as exc:
            raise GitCommandFailed(f"could not hash untracked file in {target!r} (errno {exc.errno})") from None
        hashes.append(f"{digest}  {display_path(path)}\n")
    readable_status = "\n".join(prefix + display_path(path) for prefix, path in entries)
    return (
        (_GIT_PATH_ESCAPES if escaped else "")
        + f"# git status --porcelain=v1 -z --untracked-files=all\n{readable_status}\n"
        f"# git diff HEAD --binary sha256\n{hashlib.sha256(diff).hexdigest()}\n"
        "# untracked sha256\n" + "".join(hashes)
    )


def git_current_branch(target: str, *, timeout: int = 15, runner: Callable[..., str | bytes] = _run_git_checked) -> str:
    """Read-only `git rev-parse --abbrev-ref HEAD` for one target."""

    return _git_text(["rev-parse", "--abbrev-ref", "HEAD"], target, timeout, runner).strip()


# --------------------------------------------------------------------------
# Native session manager (Claude CLI): `claude agents --json --all` only.
# --------------------------------------------------------------------------


class ManagerUnavailable(RuntimeError):
    """The native session manager could not be reached (CLI missing, etc.)."""


class ManagerSchemaError(RuntimeError):
    """The manager's JSON output does not match the documented schema."""


REQUIRED_SESSION_FIELDS: tuple[str, ...] = ("name",)
KNOWN_SESSION_STATES = {"working", "blocked", "done", "failed", "stopped"}


def validate_manager_session_schema(session: Any) -> None:
    """Fail loudly on drift from the documented `claude agents --json --all` schema.

    Only the fields documented in docs/agent-workflow.md ("Claude Code")
    are required/validated: `name` must be present; `state`, when
    present, must be one of the documented values; `status: waiting`
    requires `waitingFor`. Interactive sessions may omit `state`/`status`
    (documented), so their absence alone is not a schema error.
    """

    if not isinstance(session, dict):
        raise ManagerSchemaError(f"manager session entry is not an object: {session!r}")
    missing = [field for field in REQUIRED_SESSION_FIELDS if field not in session]
    if missing:
        raise ManagerSchemaError(
            f"manager session missing required field(s) {missing}; got keys={sorted(session.keys())}"
        )
    if "state" in session and session["state"] not in KNOWN_SESSION_STATES:
        raise ManagerSchemaError(f"unknown manager session state: {session['state']!r}")
    if session.get("status") == "waiting" and "waitingFor" not in session:
        raise ManagerSchemaError("manager session status=waiting without waitingFor")


def list_manager_sessions(*, cli: str = "claude", timeout: int = 10) -> list[dict]:
    """Call `claude agents --json --all` (read-only) and return the parsed list.

    Raises `ManagerUnavailable` if the CLI is not installed or errors out,
    and `ManagerSchemaError` if the output is not the documented JSON
    array. Callers decide whether "unavailable" is fatal for their
    transition; preflight treats it as a skipped, noted check rather than
    a hard failure, since the kit-tooling development environment may not
    have the Claude CLI installed.
    """

    exe = shutil.which(cli)
    if exe is None:
        raise ManagerUnavailable(f"{cli!r} not found on PATH")
    try:
        proc = subprocess.run(
            [exe, "agents", "--json", "--all"],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            stdin=subprocess.DEVNULL,
        )
    except OSError as exc:  # pragma: no cover - defensive
        raise ManagerUnavailable(str(exc)) from exc
    if proc.returncode != 0:
        raise ManagerUnavailable(
            f"`{cli} agents --json --all` exited {proc.returncode}: {proc.stderr.strip()}"
        )
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise ManagerSchemaError(f"manager output is not valid JSON: {exc}") from exc
    if not isinstance(data, list):
        raise ManagerSchemaError(f"expected a JSON array of sessions, got {type(data).__name__}")
    for session in data:
        validate_manager_session_schema(session)
    return data


# --------------------------------------------------------------------------
# CLI version header (declared by every executable script; checked by
# kit-lint against the installed `claude --version`).
# --------------------------------------------------------------------------

_CLI_VERSION_RE = re.compile(r"Minimum tested Claude CLI version:\s*(.+)")


def declared_cli_version(script_path: Path) -> str:
    """Read the "Minimum tested Claude CLI version: ..." header line.

    Raises `ValueError` if the script does not declare one (kit-lint
    treats that as a failure — every executable script must declare it,
    even when the value is "none (neutral script; no native CLI invoked)").
    """

    text = Path(script_path).read_text(encoding="utf-8")
    match = _CLI_VERSION_RE.search(text)
    if not match:
        raise ValueError(f"{script_path} does not declare 'Minimum tested Claude CLI version'")
    return match.group(1).strip().rstrip('"')


def installed_claude_version(*, cli: str = "claude", timeout: int = 10) -> str | None:
    """Return the installed `claude --version` output, or None if unavailable."""

    exe = shutil.which(cli)
    if exe is None:
        return None
    try:
        proc = subprocess.run(
            [exe, "--version"], capture_output=True, text=True, timeout=timeout, check=False,
            stdin=subprocess.DEVNULL,
        )
    except OSError:  # pragma: no cover - defensive
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout.strip() or proc.stderr.strip() or None


def parse_version(text: str) -> tuple[int, ...] | None:
    """Extract a dotted numeric version (e.g. "2.1.267") from free text."""

    match = re.search(r"(\d+(?:\.\d+)+)", text)
    if not match:
        return None
    return tuple(int(part) for part in match.group(1).split("."))


@dataclasses.dataclass
class Sanitized:
    """Marker wrapper documenting that a value has been sanitized for
    `.agent-state/` output (enumerated fields only, never a full
    environment dump, transcript, or complete log)."""

    value: Any


def enumerate_only(mapping: dict, allowed_keys: Iterable[str]) -> dict:
    """Return only the allowed keys from `mapping`, sanitized for `.agent-state/`."""

    allowed = set(allowed_keys)
    return {k: v for k, v in mapping.items() if k in allowed}
