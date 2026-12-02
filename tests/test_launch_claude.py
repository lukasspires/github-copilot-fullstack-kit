"""Tests for scripts/launch_claude.py — G2 transition
`prepared -> launched | uncertain`.

Never invokes the real `claude` binary: `subprocess.run` is always
injected. `run_launch` is exercised against a self-contained temp
kit_root+handoff (same pattern as tests/test_preflight.py's `_KitFixture`)
so both the `preflight`-first fail-fast path and the launch path are real
code, not stubs.
"""

from __future__ import annotations

import contextlib
import datetime
import json
import multiprocessing
import os
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import scripts.state as st
from scripts import launch_claude, preflight

AT = datetime.datetime(2026, 1, 1, 10, 0, 0, tzinfo=datetime.timezone.utc)

# The real example from docs/agent-workflow.md's "Claude Code" section
# (acceptance criterion 5), reproduced verbatim as a handoff body.
REDMINE_HANDOFF_TEXT = """\
# redmine-1234 — java-backend — 01 — implementação

## Objective

Demo objective matching docs/agent-workflow.md's Claude Code example.

## Role and profile

- **Role:** java-backend
- **Absolute profile (read explicitly):** `/absolute/kit/.claude/agents/java-backend.md`

## Roots

- **kit_root:** `/absolute/kit`
- **target_root:** `/absolute/api`

## Write scope

- Assigned scope only.

## Acceptance criteria

1. Demo criterion.

## Assignment metadata

- **Task:** redmine-1234
- **nn:** 01
- **Type:** implementação
- **Receipt path (write here only):** `/absolute/kit/.agent-state/api/tasks/redmine-1234/01-java-backend-receipt.md`
- **Granted allowlist:** `Bash(mvn test)`
"""

EXPECTED_DOC_ARGV = [
    "claude", "--bg", "--agent", "java-backend",
    "--name", "redmine-1234 — java-backend — 01 — implementação",
    "--add-dir", "/absolute/api",
    "--settings",
    '{"worktree":{"bgIsolation":"none"},"hooks":{"Stop":[{"hooks":[{"type":"command","command":"python3 /absolute/kit/scripts/marina/__main__.py hook require-receipt --receipt /absolute/kit/.agent-state/api/tasks/redmine-1234/01-java-backend-receipt.md --handoff /absolute/kit/.agent-state/api/tasks/redmine-1234/01-java-backend-handoff.md"}]}]}}',
    "--permission-mode", "dontAsk",
    "--strict-mcp-config",
    "--allowedTools",
    "Edit(//absolute/api/**)",
    "Edit(//absolute/kit/.agent-state/api/tasks/redmine-1234/01-java-backend-receipt.md)",
    "Bash(mvn test)",
    "--",
    "Act as java-backend. Read /absolute/kit/.claude/agents/java-backend.md and "
    "/absolute/kit/.agent-state/api/tasks/redmine-1234/01-java-backend-handoff.md, then execute the assignment.",
]


class ParseHandoffTests(unittest.TestCase):
    def test_parses_the_documented_example(self):
        data = launch_claude.parse_handoff(REDMINE_HANDOFF_TEXT)
        self.assertEqual(data.task, "redmine-1234")
        self.assertEqual(data.role, "java-backend")
        self.assertEqual(data.nn, 1)
        self.assertEqual(data.type_, "implementação")
        self.assertEqual(data.profile, "/absolute/kit/.claude/agents/java-backend.md")
        self.assertEqual(data.targets, ["/absolute/api"])
        self.assertEqual(data.allowlist, ["Bash(mvn test)"])

    def test_missing_title_line_refused(self):
        with self.assertRaises(launch_claude.LaunchRefused):
            launch_claude.parse_handoff("no title line here\n")


class BuildArgvDocumentedExampleTest(unittest.TestCase):
    """Acceptance criterion 5: field-for-field match against the real
    docs/agent-workflow.md example."""

    def test_argv_matches_field_for_field(self):
        data = launch_claude.parse_handoff(REDMINE_HANDOFF_TEXT)
        argv = launch_claude.build_argv(
            data,
            handoff_path="/absolute/kit/.agent-state/api/tasks/redmine-1234/01-java-backend-handoff.md",
            receipt_path="/absolute/kit/.agent-state/api/tasks/redmine-1234/01-java-backend-receipt.md",
            kit_root=Path("/absolute/kit"),
        )
        self.assertEqual(argv, EXPECTED_DOC_ARGV)


class ForbiddenConstructionTests(unittest.TestCase):
    """Acceptance criterion 6: one test per forbidden flag/behavior, plus
    the bare/wildcard --allowedTools case. All via build_argv; never a
    real subprocess call."""

    def _data(self, allowlist: list[str] | None = None):
        data = launch_claude.parse_handoff(REDMINE_HANDOFF_TEXT)
        if allowlist is not None:
            data.allowlist = allowlist
        return data

    def test_default_argv_never_emits_bypass_or_permission_prompts(self):
        """Regression: the fixed mode `dontAsk` must not loosen the ban.
        No emitted token may contain `bypassPermissions` or
        `--permission-prompts`, and the mode value is exactly `dontAsk`."""
        argv = launch_claude.build_argv(self._data(), handoff_path="/x", receipt_path="/kit/r.md", kit_root=Path("/kit"), extra_args=["--verbose"])
        for token in argv:
            self.assertNotIn("bypassPermissions", token)
            self.assertNotIn("--permission-prompts", token)
        self.assertEqual(argv.count("--permission-mode"), 1)
        self.assertEqual(argv[argv.index("--permission-mode") + 1], "dontAsk")
        self.assertIn("bypassPermissions", launch_claude.FORBIDDEN_EXTRA_ARG_TOKENS)
        self.assertIn("--permission-prompts", launch_claude.FORBIDDEN_EXTRA_ARG_TOKENS)
        self.assertNotIn("dontAsk", launch_claude.FORBIDDEN_EXTRA_ARG_TOKENS)

    def test_refuses_bypass_permissions(self):
        with self.assertRaises(launch_claude.LaunchRefused):
            launch_claude.build_argv(self._data(), handoff_path="/x", receipt_path="/kit/r.md", kit_root=Path("/kit"), extra_args=["--permission-mode", "bypassPermissions"])

    def test_refuses_permission_prompts_none(self):
        with self.assertRaises(launch_claude.LaunchRefused):
            launch_claude.build_argv(self._data(), handoff_path="/x", receipt_path="/kit/r.md", kit_root=Path("/kit"), extra_args=["--permission-prompts", "none"])

    def test_refuses_resume(self):
        with self.assertRaises(launch_claude.LaunchRefused):
            launch_claude.build_argv(self._data(), handoff_path="/x", receipt_path="/kit/r.md", kit_root=Path("/kit"), extra_args=["--resume", "some-id"])

    def test_refuses_continue(self):
        with self.assertRaises(launch_claude.LaunchRefused):
            launch_claude.build_argv(self._data(), handoff_path="/x", receipt_path="/kit/r.md", kit_root=Path("/kit"), extra_args=["--continue"])

    def test_refuses_fork_session(self):
        with self.assertRaises(launch_claude.LaunchRefused):
            launch_claude.build_argv(self._data(), handoff_path="/x", receipt_path="/kit/r.md", kit_root=Path("/kit"), extra_args=["--fork-session"])

    def test_refuses_bare_bash_allowlist_entry(self):
        with self.assertRaises(launch_claude.LaunchRefused):
            launch_claude.build_argv(self._data(allowlist=["Bash"]), handoff_path="/x", receipt_path="/kit/r.md", kit_root=Path("/kit"))

    def test_refuses_wildcard_bash_allowlist_entry(self):
        with self.assertRaises(launch_claude.LaunchRefused):
            launch_claude.build_argv(self._data(allowlist=["Bash(*)"]), handoff_path="/x", receipt_path="/kit/r.md", kit_root=Path("/kit"))

    def test_refuses_file_write_rules_in_allowlist(self):
        for entry in ("Edit", "Edit(//abs/**)", "edit(src/**)", "Write", "NotebookEdit", "MultiEdit"):
            with self.subTest(entry=entry):
                data = self._data(allowlist=["Bash(mvn test)", entry])
                with self.assertRaises(launch_claude.LaunchRefused):
                    launch_claude.build_argv(data, handoff_path="/x", receipt_path="/kit/r.md", kit_root=Path("/kit"))

    def test_permission_mode_is_dont_ask(self):
        argv = launch_claude.build_argv(self._data(), handoff_path="/x", receipt_path="/kit/r.md", kit_root=Path("/kit"))
        self.assertEqual(argv[argv.index("--permission-mode") + 1], "dontAsk")
        self.assertNotIn("auto", argv)

    def test_ordinary_extra_args_are_not_refused(self):
        argv = launch_claude.build_argv(self._data(), handoff_path="/x", receipt_path="/kit/r.md", kit_root=Path("/kit"), extra_args=["--model", "sonnet"])
        self.assertIn("--model", argv)

    def test_controlled_or_duplicate_extra_flags_are_refused(self):
        for extra in (
            ["--allowedTools", "Bash(*)"], ["--add-dir", "/wrong"],
            ["--permission-mode", "auto"], ["--settings", "{}"],
            ["--model", "--allowedTools", "Bash(*)"],
            ["--verbose", "--verbose"], ["--model", "sonnet", "--model", "opus"],
        ):
            with self.subTest(extra=extra), self.assertRaises(launch_claude.LaunchRefused):
                launch_claude.build_argv(self._data(), handoff_path="/x", receipt_path="/kit/r.md", kit_root=Path("/kit"), extra_args=extra)


class WriteRulesAndSettingsTests(unittest.TestCase):
    def test_writer_rules_cover_each_target_then_receipt(self):
        self.assertEqual(
            launch_claude.derive_write_rules("writer", ["/abs/api", "/abs/bff"], "/kit/.agent-state/p/tasks/t/01-x-receipt.md"),
            ["Edit(//abs/api/**)", "Edit(//abs/bff/**)", "Edit(//kit/.agent-state/p/tasks/t/01-x-receipt.md)"],
        )

    def test_reader_rules_are_receipt_only(self):
        self.assertEqual(
            launch_claude.derive_write_rules("reader", ["/abs/api"], "/kit/r.md"),
            ["Edit(//kit/r.md)"],
        )

    def test_target_paths_are_normalized(self):
        self.assertEqual(
            launch_claude.derive_write_rules("writer", ["/abs/api/", "/abs/x/../bff"], "/kit/r.md")[:2],
            ["Edit(//abs/api/**)", "Edit(//abs/bff/**)"],
        )

    def test_relative_target_refused(self):
        with self.assertRaises(launch_claude.LaunchRefused):
            launch_claude.derive_write_rules("writer", ["rel/api"], "/kit/r.md")

    def test_relative_receipt_refused(self):
        with self.assertRaises(launch_claude.LaunchRefused):
            launch_claude.derive_write_rules("reader", [], "r.md")

    def test_settings_shape(self):
        settings = json.loads(launch_claude.build_settings(Path("/kit"), "/kit/r.md", "/kit/h.md"))
        self.assertEqual(settings["worktree"], {"bgIsolation": "none"})
        command = settings["hooks"]["Stop"][0]["hooks"][0]
        self.assertEqual(command["type"], "command")
        self.assertEqual(
            shlex.split(command["command"]),
            ["python3", "/kit/scripts/marina/__main__.py", "hook", "require-receipt", "--receipt", "/kit/r.md", "--handoff", "/kit/h.md"],
        )

    def test_hook_command_survives_spaces(self):
        settings = json.loads(launch_claude.build_settings(Path("/my kit"), "/my kit/r 1.md", "/my kit/h 1.md"))
        argv = shlex.split(settings["hooks"]["Stop"][0]["hooks"][0]["command"])
        self.assertEqual(argv[1], "/my kit/scripts/marina/__main__.py")
        self.assertEqual(argv[-3:], ["/my kit/r 1.md", "--handoff", "/my kit/h 1.md"])


class ExtractShortIdTests(unittest.TestCase):
    def test_extracts_real_shaped_id(self):
        self.assertEqual(launch_claude.extract_short_id("Started background session 182689df\n"), "182689df")

    def test_last_match_wins(self):
        stdout = "note: 12345678\nStarted background session c1897dee\n"
        self.assertEqual(launch_claude.extract_short_id(stdout), "c1897dee")

    def test_no_match_returns_none(self):
        self.assertIsNone(launch_claude.extract_short_id("timed out waiting for a response\n"))


HANDOFF_TEMPLATE = """\
# {task} — {role} — {nn:02d} — {type_}

## Objective

Demo objective for launch-claude tests.

## Role and profile

- **Role:** {role}
- **Absolute profile (read explicitly):** `{profile}`

## Roots

- **kit_root / target_root:** `{kit_root}`

## Write scope

- Assigned scope only.

## Acceptance criteria

1. Demo criterion.

## Assignment metadata

- **Receipt path (write here only):** `{receipt}`
- **Granted allowlist:** {allowlist}
"""


class _KitFixture:
    """A minimal, disposable kit_root with one reserved assignment
    (same shape as tests/test_preflight.py's `_KitFixture`)."""

    def __init__(self, tmp_path: Path, *, allowlist: list[str]):
        self.kit_root = tmp_path
        (self.kit_root / "AGENTS.md").write_text("Agent operating guide.\n", encoding="utf-8")
        (self.kit_root / "CLAUDE.md").write_text("Claude runtime notes.\n", encoding="utf-8")
        agents_dir = self.kit_root / ".claude" / "agents"
        agents_dir.mkdir(parents=True)
        self.profile_path = agents_dir / "node-backend.md"
        self.profile_path.write_text("---\nname: node-backend\n---\nDemo profile body.\n", encoding="utf-8")

        task_dir = self.kit_root / ".agent-state" / "demo-project" / "tasks" / "demo-task"
        task_dir.mkdir(parents=True)
        self.task_dir = task_dir
        self.state_path = task_dir / "state.toml"

        task = st.Task(
            project="demo-project", slug="demo-task", title="Demo task", phase="implementation",
            kit_root=str(self.kit_root), targets=[str(self.kit_root)],
            journal=str(task_dir.relative_to(self.kit_root) / "checkpoint.md"),
            next_nn=1, created_at=AT, updated_at=AT,
        )
        doc = st.StateDoc(schema=1, task=task, assignments=[])
        self.assignment = st.add_assignment(
            doc, role="node-backend", type_="implementação", edge="inicia", predecessor=0,
            targets=[str(self.kit_root)], allowlist=allowlist, at=AT,
        )
        st.write_state(self.state_path, doc)

        handoff_path = self.kit_root / self.assignment.handoff
        handoff_path.write_text(
            HANDOFF_TEMPLATE.format(
                task="demo-task", role="node-backend", nn=1, type_="implementação",
                profile=self.profile_path, kit_root=self.kit_root,
                receipt=self.kit_root / self.assignment.receipt,
                allowlist=", ".join(f"`{a}`" for a in allowlist),
            ),
            encoding="utf-8",
        )
        subprocess.run(["git", "init", "-q"], cwd=str(self.kit_root), check=True)


def _fake_which(available: set[str]):
    def which(cmd: str) -> str | None:
        return f"/usr/bin/{cmd}" if cmd in available else None

    return which


def _no_sessions() -> list[dict]:
    return []


class _RecordingSubprocess:
    def __init__(self, stdout: str, returncode: int = 0, stderr: str = ""):
        self.stdout = stdout
        self.returncode = returncode
        self.stderr = stderr
        self.calls: list[list[str]] = []
        self.kwargs: list[dict] = []

    def __call__(self, argv, **kwargs):
        self.calls.append(list(argv))
        self.kwargs.append(kwargs)
        return subprocess.CompletedProcess(argv, self.returncode, stdout=self.stdout, stderr=self.stderr)


def _launch_with_fixture_manager(*args, list_sessions=_no_sessions, **kwargs):
    return launch_claude.run_launch(*args, list_sessions=list_sessions, **kwargs)


class RunLaunchTests(unittest.TestCase):
    def test_prepared_launch_refuses_an_unavailable_manager(self):
        with tempfile.TemporaryDirectory() as tmp:
            fixture = _KitFixture(Path(tmp), allowlist=["Bash(git status --short)"])
            ready = preflight.run_preflight(fixture.state_path, 1, kit_root=fixture.kit_root,
                                            which=_fake_which({"git"}), list_sessions=_no_sessions)
            self.assertTrue(ready.ok, ready.reasons)
            recorder = _RecordingSubprocess("started 182689df\n")

            def offline():
                raise preflight.common.ManagerUnavailable("fixture")

            result = _launch_with_fixture_manager(fixture.state_path, 1, kit_root=fixture.kit_root,
                                                 run_subprocess=recorder, list_sessions=offline)
            self.assertFalse(result.ok)
            self.assertIn("native manager unavailable", result.reasons[0])
            self.assertEqual(recorder.calls, [])
            self.assertEqual(st.read_state(fixture.state_path).get_assignment(1).state, "prepared")

    def test_preflight_failure_aborts_before_constructing_anything(self):
        """Acceptance criterion 7."""

        with tempfile.TemporaryDirectory() as tmp:
            fixture = _KitFixture(Path(tmp), allowlist=["Bash(cd /x && node --test)"])
            recorder = _RecordingSubprocess("182689df\n")

            def failing_preflight(*args, **kwargs):
                return preflight.run_preflight(
                    *args, which=_fake_which({"git"}), list_sessions=_no_sessions, **kwargs
                )

            result = _launch_with_fixture_manager(
                fixture.state_path, 1, kit_root=fixture.kit_root,
                run_preflight=failing_preflight, run_subprocess=recorder,
            )
            self.assertFalse(result.ok)
            self.assertIsNone(result.argv)
            self.assertEqual(recorder.calls, [], "must not construct/launch anything after preparation_failed")

            doc = st.read_state(fixture.state_path)
            self.assertEqual(doc.get_assignment(1).state, "preparation_failed")

    def test_successful_preflight_then_launch_records_launched(self):
        with tempfile.TemporaryDirectory() as tmp:
            fixture = _KitFixture(Path(tmp), allowlist=["Bash(git status --short)"])
            recorder = _RecordingSubprocess("Started background session 182689df\n")

            def ok_preflight(*args, **kwargs):
                return preflight.run_preflight(
                    *args, which=_fake_which({"git"}), list_sessions=_no_sessions, **kwargs
                )

            result = _launch_with_fixture_manager(
                fixture.state_path, 1, kit_root=fixture.kit_root,
                run_preflight=ok_preflight, run_subprocess=recorder,
            )
            self.assertTrue(result.ok, result.reasons)
            self.assertEqual(result.session_id, "182689df")
            self.assertEqual(len(recorder.calls), 1, "never launch more than one session per invocation")

            doc = st.read_state(fixture.state_path)
            assignment = doc.get_assignment(1)
            self.assertEqual(assignment.state, "launched")
            self.assertEqual(assignment.native.id, "182689df")

    def test_launch_uses_validated_paths_for_relative_root_and_root_alias(self):
        for spelling in ("relative", "alias"):
            with self.subTest(spelling=spelling), tempfile.TemporaryDirectory() as tmp:
                parent = Path(tmp).resolve()
                kit = parent / "kit"
                kit.mkdir()
                fixture = _KitFixture(kit, allowlist=["Bash(git status --short)"])
                state_path = fixture.state_path
                if spelling == "relative":
                    root_arg = Path("kit")
                    state_path = state_path.relative_to(parent)
                else:
                    root_arg = parent / "kit-alias"
                    root_arg.symlink_to(kit, target_is_directory=True)
                recorder = _RecordingSubprocess("182689df\n")

                def prepare(path, nn, *, kit_root):
                    return preflight.run_preflight(
                        path, nn, kit_root=kit_root, now=AT,
                        which=_fake_which({"git"}), list_sessions=_no_sessions,
                        git_status_diff=lambda target: "clean\n",
                    )

                preparation = mock.Mock(wraps=prepare)
                with contextlib.chdir(parent):
                    result = _launch_with_fixture_manager(
                        state_path, 1, kit_root=root_arg, run_preflight=preparation,
                        run_subprocess=recorder, now=lambda: AT,
                    )

                self.assertTrue(result.ok, result.reasons)
                preparation.assert_called_once_with(fixture.state_path, 1, kit_root=kit)
                argv, = recorder.calls
                handoff = kit / fixture.assignment.handoff
                receipt = kit / fixture.assignment.receipt
                self.assertEqual(
                    argv[-1], f"Act as node-backend. Read {fixture.profile_path} and "
                    f"{handoff}, then execute the assignment.",
                )
                self.assertIn(f"Edit(/{receipt})", argv)
                settings = json.loads(argv[argv.index("--settings") + 1])
                command = settings["hooks"]["Stop"][0]["hooks"][0]["command"]
                self.assertEqual(shlex.split(command), [
                    "python3", str(kit / "scripts" / "marina" / "__main__.py"),
                    "hook", "require-receipt", "--receipt", str(receipt), "--handoff", str(handoff),
                ])
                assignment = st.read_state(fixture.state_path).get_assignment(1)
                self.assertEqual([event.to for event in assignment.events], ["reserved", "prepared", "uncertain", "launched"])
                self.assertEqual(assignment.native.id, "182689df")

    def _launch_ok(self, fixture, recorder):
        def ok_preflight(*args, **kwargs):
            return preflight.run_preflight(
                *args, which=_fake_which({"git"}), list_sessions=_no_sessions, **kwargs
            )

        return _launch_with_fixture_manager(
            fixture.state_path, 1, kit_root=fixture.kit_root,
            run_preflight=ok_preflight, run_subprocess=recorder,
        )

    def test_launch_closes_stdin(self):
        # A child `claude` reads inherited stdin and acts on it (F1, X1).
        with tempfile.TemporaryDirectory() as tmp:
            fixture = _KitFixture(Path(tmp), allowlist=["Bash(git status --short)"])
            recorder = _RecordingSubprocess("Started background session 182689df\n")
            result = self._launch_ok(fixture, recorder)
            self.assertTrue(result.ok, result.reasons)
            self.assertIs(recorder.kwargs[0]["stdin"], subprocess.DEVNULL)

    def test_launched_event_note_counts_write_rules(self):
        with tempfile.TemporaryDirectory() as tmp:
            fixture = _KitFixture(Path(tmp), allowlist=["Bash(git status --short)"])
            recorder = _RecordingSubprocess("Started background session 182689df\n")
            result = self._launch_ok(fixture, recorder)
            self.assertTrue(result.ok, result.reasons)
            note = st.read_state(fixture.state_path).get_assignment(1).events[-1].note
            self.assertIn("write_rules=2", note)
            argv = recorder.calls[0]
            receipt = str(fixture.kit_root / fixture.assignment.receipt)
            self.assertIn(f"Edit(/{fixture.kit_root}/**)", argv)
            self.assertIn(f"Edit(/{receipt})", argv)

    def test_no_id_captured_records_uncertain_not_launched(self):
        with tempfile.TemporaryDirectory() as tmp:
            fixture = _KitFixture(Path(tmp), allowlist=["Bash(git status --short)"])
            recorder = _RecordingSubprocess("timed out\n")

            def ok_preflight(*args, **kwargs):
                return preflight.run_preflight(
                    *args, which=_fake_which({"git"}), list_sessions=_no_sessions, **kwargs
                )

            result = _launch_with_fixture_manager(
                fixture.state_path, 1, kit_root=fixture.kit_root,
                run_preflight=ok_preflight, run_subprocess=recorder,
            )
            self.assertFalse(result.ok)
            doc = st.read_state(fixture.state_path)
            self.assertEqual(doc.get_assignment(1).state, "uncertain")

    def test_bare_allowlist_entry_aborts_before_launching(self):
        with tempfile.TemporaryDirectory() as tmp:
            fixture = _KitFixture(Path(tmp), allowlist=["Bash"])
            recorder = _RecordingSubprocess("182689df\n")

            def ok_preflight(*args, **kwargs):
                return preflight.run_preflight(
                    *args, which=_fake_which({"git"}), list_sessions=_no_sessions, **kwargs
                )

            result = _launch_with_fixture_manager(
                fixture.state_path, 1, kit_root=fixture.kit_root,
                run_preflight=ok_preflight, run_subprocess=recorder,
            )
            self.assertFalse(result.ok)
            self.assertEqual(recorder.calls, [])

    def test_never_invokes_the_real_claude_binary(self):
        """Source-grep sanity check: `run_subprocess` is only ever *called*
        as the injected parameter (`run_subprocess(...)`), never as a
        direct `subprocess.run(...)` call site anywhere in the module —
        every test above replaces the default with `_RecordingSubprocess`."""

        text = (Path(__file__).resolve().parent.parent / "scripts" / "launch_claude.py").read_text(encoding="utf-8")
        self.assertNotIn("subprocess.run(", text)
        self.assertIn("run_subprocess(argv", text)

    def test_launch_resynchronizes_handoff_changed_after_preflight(self):
        with tempfile.TemporaryDirectory() as tmp:
            fixture = _KitFixture(Path(tmp), allowlist=["Bash(git status --short)"])
            prepared = preflight.run_preflight(
                fixture.state_path, 1, kit_root=fixture.kit_root,
                now=AT, which=_fake_which({"git"}), list_sessions=_no_sessions,
            )
            self.assertTrue(prepared.ok, prepared.reasons)
            handoff_path = fixture.kit_root / fixture.assignment.handoff
            original = handoff_path.read_text(encoding="utf-8")
            changed = original.replace(
                f"- **target_root:** `{fixture.kit_root}`", "- **target_root:** `/wrong`",
            ).replace("- **Granted allowlist:** `Bash(git status --short)`",
                      "- **Granted allowlist:**\n  - `Bash(echo wrong)`\n"
                      "- **Granted allowlist:** `Bash(*)`\n  - `Bash(echo second wrong)`")
            handoff_path.write_text(changed, encoding="utf-8")
            recorder = _RecordingSubprocess("Started background session 182689df\n")

            result = _launch_with_fixture_manager(
                fixture.state_path, 1, kit_root=fixture.kit_root, run_subprocess=recorder,
            )
            self.assertTrue(result.ok, result.reasons)
            self.assertEqual(len(recorder.calls), 1)
            argv = recorder.calls[0]
            self.assertEqual(argv[argv.index("--add-dir") + 1], str(fixture.kit_root))
            granted = argv[argv.index("--allowedTools") + 1:argv.index("--")]
            self.assertEqual([r for r in granted if r.startswith("Bash(")], ["Bash(git status --short)"])
            self.assertNotIn("/wrong", argv)
            self.assertNotIn("Bash(echo wrong)", argv)
            self.assertNotIn("Bash(*)", argv)
            self.assertEqual(result.notes, ["synchronized handoff fields: target_root, Granted allowlist"])
            self.assertIn("synchronized: target_root, Granted allowlist",
                          st.read_state(fixture.state_path).get_assignment(1).events[-1].note)
            updated = handoff_path.read_text(encoding="utf-8")
            self.assertIn("- **target_root:** `" + str(fixture.kit_root) + "`", updated)
            self.assertNotIn("Bash(echo wrong)", updated)
            self.assertNotIn("Bash(echo second wrong)", updated)
            self.assertNotIn("Bash(*)", updated)
            self.assertEqual(updated.count("Granted allowlist:"), 1)

    def test_prepared_node_with_missing_objective_refuses_subprocess(self):
        with tempfile.TemporaryDirectory() as tmp:
            fixture = _KitFixture(Path(tmp), allowlist=["Bash(git status --short)"])
            preflight.run_preflight(fixture.state_path, 1, kit_root=fixture.kit_root,
                                    now=AT, which=_fake_which({"git"}), list_sessions=_no_sessions)
            handoff_path = fixture.kit_root / fixture.assignment.handoff
            text = handoff_path.read_text(encoding="utf-8")
            handoff_path.write_text(text.replace("Demo objective for launch-claude tests.", ""), encoding="utf-8")
            recorder = _RecordingSubprocess("182689df\n")
            result = _launch_with_fixture_manager(fixture.state_path, 1, kit_root=fixture.kit_root,
                                              run_subprocess=recorder)
            self.assertFalse(result.ok)
            self.assertEqual(recorder.calls, [])
            self.assertEqual(st.read_state(fixture.state_path).get_assignment(1).state, "prepared")

    def test_prepared_node_rejects_redirected_paths_before_handoff_read_or_launch(self):
        for field in ("journal", "handoff", "receipt"):
            with self.subTest(field=field), tempfile.TemporaryDirectory() as tmp:
                fixture = _KitFixture(Path(tmp), allowlist=["Bash(git status --short)"])
                prepared = preflight.run_preflight(
                    fixture.state_path, 1, kit_root=fixture.kit_root,
                    now=AT, which=_fake_which({"git"}), list_sessions=_no_sessions,
                )
                self.assertTrue(prepared.ok, prepared.reasons)
                doc = st.read_state(fixture.state_path)
                wrong = fixture.kit_root / "elsewhere" / f"{field}.md"
                wrong.parent.mkdir()
                wrong.write_text("do not change", encoding="utf-8")
                if field == "journal":
                    doc.task.journal = str(wrong.relative_to(fixture.kit_root))
                else:
                    setattr(doc.get_assignment(1), field, str(wrong.relative_to(fixture.kit_root)))
                st.write_state(fixture.state_path, doc)
                recorder = _RecordingSubprocess("182689df\n")

                def forbidden_read(_path):
                    self.fail("handoff was read before the path gate")

                result = _launch_with_fixture_manager(
                    fixture.state_path, 1, kit_root=fixture.kit_root,
                    read_text=forbidden_read, run_subprocess=recorder,
                )
                self.assertFalse(result.ok)
                self.assertEqual(recorder.calls, [])
                self.assertEqual(wrong.read_text(encoding="utf-8"), "do not change")

    def test_prepared_node_rejects_symlink_escaped_task_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            fixture = _KitFixture(Path(tmp), allowlist=["Bash(git status --short)"])
            prepared = preflight.run_preflight(
                fixture.state_path, 1, kit_root=fixture.kit_root,
                now=AT, which=_fake_which({"git"}), list_sessions=_no_sessions,
            )
            self.assertTrue(prepared.ok, prepared.reasons)
            moved = fixture.kit_root / "escaped-task"
            fixture.task_dir.rename(moved)
            fixture.task_dir.symlink_to(moved, target_is_directory=True)
            recorder = _RecordingSubprocess("182689df\n")
            result = _launch_with_fixture_manager(
                fixture.state_path, 1, kit_root=fixture.kit_root, run_subprocess=recorder,
            )
            self.assertFalse(result.ok)
            self.assertEqual(recorder.calls, [])

    def test_prepared_node_rejects_redirected_state_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            fixture = _KitFixture(Path(tmp), allowlist=["Bash(git status --short)"])
            prepared = preflight.run_preflight(
                fixture.state_path, 1, kit_root=fixture.kit_root,
                now=AT, which=_fake_which({"git"}), list_sessions=_no_sessions,
            )
            self.assertTrue(prepared.ok, prepared.reasons)
            wrong = fixture.kit_root / "elsewhere" / "state.toml"
            wrong.parent.mkdir()
            wrong.write_bytes(fixture.state_path.read_bytes())
            before = wrong.read_bytes()
            recorder = _RecordingSubprocess("182689df\n")
            result = _launch_with_fixture_manager(
                wrong, 1, kit_root=fixture.kit_root, run_subprocess=recorder,
            )
            self.assertFalse(result.ok)
            self.assertEqual(recorder.calls, [])
            self.assertEqual(wrong.read_bytes(), before)

    def test_symlinked_task_levels_are_refused_before_reading_state(self):
        """Plan stage 3: confinement precedes `read_state`; writes are stubbed so nothing escapes."""

        for level in ("project", "tasks", "task", "state"):
            with self.subTest(level=level), tempfile.TemporaryDirectory() as tmp:
                fixture = _KitFixture(Path(tmp), allowlist=["Bash(git status --short)"])
                outside = Path(tmp) / "outside"
                outside.mkdir()
                project = fixture.kit_root / ".agent-state" / "demo-project"
                link = {"project": project, "tasks": project / "tasks", "task": fixture.task_dir,
                        "state": fixture.state_path}[level]
                link.rename(outside / link.name)
                link.symlink_to(outside / link.name)
                recorder = _RecordingSubprocess("182689df\n")
                preflight_calls: list = []
                with mock.patch.object(launch_claude, "read_state", wraps=st.read_state) as reader, \
                        mock.patch.object(launch_claude, "update_state") as writer:
                    result = _launch_with_fixture_manager(
                        fixture.state_path, 1, kit_root=fixture.kit_root, run_subprocess=recorder,
                        run_preflight=lambda *a, **k: preflight_calls.append(a),
                    )
                self.assertFalse(result.ok)
                self.assertIn("symlink", " ".join(result.reasons))
                reader.assert_not_called()
                writer.assert_not_called()
                self.assertEqual((recorder.calls, preflight_calls), ([], []))

    def test_kit_with_spaces_and_accents_launches(self):
        with tempfile.TemporaryDirectory() as tmp:
            kit = Path(tmp) / "meu kit — ação"
            kit.mkdir()
            fixture = _KitFixture(kit, allowlist=["Bash(git status --short)"])
            handoff = fixture.kit_root / fixture.assignment.handoff
            handoff.write_text(handoff.read_text(encoding="utf-8").replace(f":** {kit}\n", f":** `{kit}`\n"),
                               encoding="utf-8")
            recorder = _RecordingSubprocess("182689df\n")

            def prepare(*args, **kwargs):
                return preflight.run_preflight(*args, which=_fake_which({"git"}), list_sessions=_no_sessions,
                                               git_status_diff=lambda target: "clean\n", **kwargs)

            result = _launch_with_fixture_manager(fixture.state_path, 1, kit_root=fixture.kit_root,
                                              run_subprocess=recorder, run_preflight=prepare)
            self.assertTrue(result.ok, result.reasons)
            self.assertEqual(len(recorder.calls), 1)
            self.assertIn(f"Edit(/{fixture.kit_root / fixture.assignment.receipt})", recorder.calls[0])


FAKE_SECRET = "sk-FAKE-0000-not-a-real-credential"
FAKE_PATH = "/home/fake-user/private/project"
CONTROL = "\x1b]0;evil\x07\x1b[31m"
FIXED_NOW = datetime.datetime(2026, 3, 4, 5, 6, 7, tzinfo=datetime.timezone.utc)


class _RaisingSubprocess:
    """Fake `subprocess.run` that records each call and raises `exc`."""

    def __init__(self, exc: BaseException):
        self.exc = exc
        self.calls: list[list[str]] = []
        self.kwargs: list[dict] = []

    def __call__(self, argv, **kwargs):
        self.calls.append(list(argv))
        self.kwargs.append(kwargs)
        raise self.exc


def _exit_during_launch(state_path, kit_root):
    def emit(*args, **kwargs):
        os._exit(23)

    _launch_with_fixture_manager(state_path, 1, kit_root=kit_root, run_subprocess=emit)


class UncertainLaunchTests(unittest.TestCase):
    """An attempted launch that cannot be confirmed is recorded as
    `uncertain` (never left `prepared`, never retried), with a bounded,
    sanitized diagnostic that never echoes stderr, stdout, argv or env."""

    def _ok_preflight(self, *args, **kwargs):
        return preflight.run_preflight(*args, which=_fake_which({"git"}), list_sessions=_no_sessions, **kwargs)

    def _launch(self, fixture, fake, now=None):
        kwargs = {"now": now} if now is not None else {}
        return _launch_with_fixture_manager(
            fixture.state_path, 1, kit_root=fixture.kit_root,
            run_preflight=self._ok_preflight, run_subprocess=fake, **kwargs,
        )

    def _assert_uncertain_and_clean(self, fixture, result, fake):
        self.assertFalse(result.ok)
        self.assertIsNone(result.session_id)
        self.assertEqual(len(fake.calls), 1, "exactly one emission")
        self.assertIs(fake.kwargs[0]["stdin"], subprocess.DEVNULL)
        assignment = st.read_state(fixture.state_path).get_assignment(1)
        self.assertEqual(assignment.state, "uncertain")
        self.assertEqual(assignment.native.id, "")
        note = assignment.events[-1].note
        self.assertEqual(assignment.events[-1].by, "launch-claude")
        state_text = fixture.state_path.read_text(encoding="utf-8")
        channels = [note, state_text, *result.reasons, *result.notes]
        for channel in channels:
            for forbidden in (FAKE_SECRET, FAKE_PATH, "\x1b", "\x07", "--allowedTools", "Act as"):
                self.assertNotIn(forbidden, channel)
        for reason in result.reasons:
            self.assertLessEqual(len(reason), 300)
        return note

    def test_timeout_records_uncertain_and_retry_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            fixture = _KitFixture(Path(tmp), allowlist=["Bash(git status --short)"])
            exc = subprocess.TimeoutExpired(
                cmd=["claude", "--bg", FAKE_SECRET], timeout=30,
                output=f"partial {FAKE_SECRET}", stderr=f"{CONTROL}{FAKE_PATH}",
            )
            fake = _RaisingSubprocess(exc)
            result = self._launch(fixture, fake, now=lambda: FIXED_NOW)
            note = self._assert_uncertain_and_clean(fixture, result, fake)
            self.assertIn("timeout", note)

            retry = self._launch(fixture, fake, now=lambda: FIXED_NOW)
            self.assertFalse(retry.ok)
            self.assertEqual(len(fake.calls), 1, "an uncertain node is never relaunched automatically")
            self.assertEqual(st.read_state(fixture.state_path).get_assignment(1).state, "uncertain")

    def test_oserror_records_uncertain(self):
        for exc in (
            FileNotFoundError(2, f"No such file {FAKE_SECRET}", FAKE_PATH),
            PermissionError(13, f"denied {CONTROL}", FAKE_PATH),
            UnicodeDecodeError("utf-8", f"{FAKE_SECRET}".encode(), 0, 1, f"bad {FAKE_PATH}"),
        ):
            with self.subTest(exc=type(exc).__name__), tempfile.TemporaryDirectory() as tmp:
                fixture = _KitFixture(Path(tmp), allowlist=["Bash(git status --short)"])
                fake = _RaisingSubprocess(exc)
                result = self._launch(fixture, fake, now=lambda: FIXED_NOW)
                note = self._assert_uncertain_and_clean(fixture, result, fake)
                self.assertIn(type(exc).__name__, note)

    def test_nonzero_exit_keeps_sanitized_diagnostic(self):
        cases = (
            (f"{CONTROL}Error: directory {FAKE_PATH} is not trusted; token={FAKE_SECRET}\n",
             "added directory not trusted"),
            (f"weird failure {FAKE_SECRET} {CONTROL}{FAKE_PATH}\n" * 50, "stderr=present"),
            ("", "stderr=empty"),
        )
        for stderr, expected in cases:
            with self.subTest(expected=expected), tempfile.TemporaryDirectory() as tmp:
                fixture = _KitFixture(Path(tmp), allowlist=["Bash(git status --short)"])
                fake = _RecordingSubprocess(
                    f"Started background session 182689df {FAKE_SECRET}\n", returncode=1, stderr=stderr,
                )
                result = self._launch(fixture, fake, now=lambda: FIXED_NOW)
                note = self._assert_uncertain_and_clean(fixture, result, fake)
                self.assertIn("exit=1", note)
                self.assertIn(expected, note)
                self.assertIn(expected, " ".join(result.reasons))

    def test_intent_is_visible_before_subprocess_and_retry_does_not_emit(self):
        with tempfile.TemporaryDirectory() as tmp:
            fixture = _KitFixture(Path(tmp), allowlist=["Bash(git status --short)"])
            nested = _RecordingSubprocess("unexpected 44444444")
            seen = []

            def emit(*args, **kwargs):
                seen.append(st.read_state(fixture.state_path).get_assignment(1).state)
                retry = self._launch(fixture, nested)
                seen.append(retry.ok)
                return subprocess.CompletedProcess(args, 0, stdout="182689df", stderr="")

            result = self._launch(fixture, emit)
            self.assertTrue(result.ok, result.reasons)
            self.assertEqual(seen, ["uncertain", False])
            self.assertEqual(nested.calls, [])

    def test_abrupt_process_exit_during_emission_leaves_intent_for_reconciliation(self):
        with tempfile.TemporaryDirectory() as tmp:
            fixture = _KitFixture(Path(tmp), allowlist=["Bash(git status --short)"])
            self._ok_preflight(fixture.state_path, 1, kit_root=fixture.kit_root)
            context = multiprocessing.get_context("spawn")
            child = context.Process(target=_exit_during_launch, args=(fixture.state_path, fixture.kit_root))
            child.start()
            try:
                child.join(10)
                self.assertEqual(child.exitcode, 23)
            finally:
                if child.is_alive():
                    child.terminate()
                    child.join(10)
                child.close()

            node = st.read_state(fixture.state_path).get_assignment(1)
            self.assertEqual(node.state, "uncertain")
            self.assertTrue(launch_claude.has_launch_intent(node))
            fake = _RecordingSubprocess("unexpected 44444444")
            self.assertFalse(self._launch(fixture, fake).ok)
            self.assertEqual(fake.calls, [])

    def test_claim_refuses_prepared_snapshot_taken_before_other_claim(self):
        with tempfile.TemporaryDirectory() as tmp:
            fixture = _KitFixture(Path(tmp), allowlist=["Bash(git status --short)"])
            self._ok_preflight(fixture.state_path, 1, kit_root=fixture.kit_root)
            winner = _RecordingSubprocess("started 182689df")
            loser = _RecordingSubprocess("unexpected 44444444")

            def read_handoff(path):
                self.assertTrue(self._launch(fixture, winner).ok)
                return path.read_text(encoding="utf-8")

            result = _launch_with_fixture_manager(fixture.state_path, 1, kit_root=fixture.kit_root,
                                              read_text=read_handoff, run_subprocess=loser)
            self.assertFalse(result.ok)
            self.assertEqual(loser.calls, [])
            self.assertEqual(len(winner.calls), 1)
            self.assertEqual(st.read_state(fixture.state_path).get_assignment(1).native.id, "182689df")

    def test_session_id_exposed_when_node_changed_during_subprocess(self):
        with tempfile.TemporaryDirectory() as tmp:
            fixture = _KitFixture(Path(tmp), allowlist=["Bash(git status --short)"])

            def emit(*args, **kwargs):
                doc = st.read_state(fixture.state_path)
                st.append_event(doc.get_assignment(1), "abandoned", by="operator")
                st.write_state(fixture.state_path, doc)
                return subprocess.CompletedProcess(args, 0, stdout="182689df", stderr="")

            result = self._launch(fixture, emit)
            self.assertFalse(result.ok)
            self.assertEqual(result.session_id, "182689df")
            node = st.read_state(fixture.state_path).get_assignment(1)
            self.assertEqual((node.state, node.events[-1].by), ("abandoned", "operator"))

    def test_captured_id_already_confirmed_in_another_project_is_not_persisted(self):
        with tempfile.TemporaryDirectory() as tmp:
            fixture = _KitFixture(Path(tmp), allowlist=["Bash(git status --short)"])
            path = fixture.kit_root / ".agent-state" / "other" / "tasks" / "demo-task" / "state.toml"
            path.parent.mkdir(parents=True)
            target = str(fixture.kit_root.parent / "disjoint-other-target")
            peer = st.init_state(path, project="other", slug="demo-task", title="Peer",
                                 kit_root=str(fixture.kit_root), targets=[target], at=AT)
            st.write_state(path, peer)

            def emit(argv, **kwargs):
                def confirm(doc):
                    node = st.add_assignment(doc, role="node-backend", type_="implementação", edge="inicia",
                                             predecessor=0, targets=[target], allowlist=[], at=AT)
                    st.append_event(node, "prepared", by="fixture", at=AT)
                    st.append_event(node, "launched", by="fixture", at=AT)
                    node.native.id = "182689df"

                st.update_state(path, confirm)
                return subprocess.CompletedProcess(argv, 0, "started 182689df", "")

            result = self._launch(fixture, emit)
            self.assertFalse(result.ok)
            self.assertEqual(result.session_id, "182689df")
            self.assertIn("already recorded", " ".join(result.reasons))
            node = st.read_state(fixture.state_path).get_assignment(1)
            self.assertEqual((node.state, node.native.id), ("uncertain", ""))

    def test_capture_preserves_id_in_structured_result_when_publication_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            fixture = _KitFixture(Path(tmp), allowlist=["Bash(git status --short)"])
            write_state = st.write_state

            def write_without_confirmation(path, doc):
                if doc.get_assignment(1).state == "launched":
                    raise OSError("fixture write failed")
                write_state(path, doc)

            with mock.patch.object(st, "write_state", side_effect=write_without_confirmation):
                result = self._launch(fixture, _RecordingSubprocess("started 182689df"))
            self.assertFalse(result.ok)
            self.assertEqual(result.session_id, "182689df")
            self.assertIn("state persistence failed (OSError)", " ".join(result.reasons))
            node = st.read_state(fixture.state_path).get_assignment(1)
            self.assertEqual((node.state, node.native.id), ("uncertain", ""))

    def test_uncertain_uses_injected_clock(self):
        with tempfile.TemporaryDirectory() as tmp:
            fixture = _KitFixture(Path(tmp), allowlist=["Bash(git status --short)"])
            fake = _RecordingSubprocess("no id here\n", returncode=0)
            result = self._launch(fixture, fake, now=lambda: FIXED_NOW)
            note = self._assert_uncertain_and_clean(fixture, result, fake)
            self.assertIn("exit=0", note)
            event = st.read_state(fixture.state_path).get_assignment(1).events[-1]
            self.assertEqual(event.at, FIXED_NOW)


class RunLaunchForbiddenPipelineTests(unittest.TestCase):
    """Acceptance criterion 6, at the full `run_launch` level: each of the
    five forbidden flags/behaviors, passed through as `extra_args`, aborts
    before the mocked `subprocess` is ever called — one test per case."""

    def _run_with_extra_args(self, extra_args: list[str]):
        with tempfile.TemporaryDirectory() as tmp:
            fixture = _KitFixture(Path(tmp), allowlist=["Bash(git status --short)"])
            recorder = _RecordingSubprocess("182689df\n")

            def ok_preflight(*args, **kwargs):
                return preflight.run_preflight(
                    *args, which=_fake_which({"git"}), list_sessions=_no_sessions, **kwargs
                )

            result = _launch_with_fixture_manager(
                fixture.state_path, 1, kit_root=fixture.kit_root,
                run_preflight=ok_preflight, run_subprocess=recorder, extra_args=extra_args,
            )
            self.assertFalse(result.ok)
            self.assertEqual(recorder.calls, [], f"must never call the mocked subprocess for {extra_args!r}")
            return result

    def test_pipeline_refuses_bypass_permissions(self):
        self._run_with_extra_args(["--permission-mode", "bypassPermissions"])

    def test_pipeline_refuses_permission_prompts_none(self):
        self._run_with_extra_args(["--permission-prompts", "none"])

    def test_pipeline_refuses_resume(self):
        self._run_with_extra_args(["--resume", "some-id"])

    def test_pipeline_refuses_continue(self):
        self._run_with_extra_args(["--continue"])

    def test_pipeline_refuses_fork_session(self):
        self._run_with_extra_args(["--fork-session"])

    def test_pipeline_refuses_controlled_and_duplicate_extra_flags(self):
        for extra in (
            ["--allowedTools", "Bash(*)"], ["--add-dir", "/wrong"],
            ["--permission-mode", "auto"], ["--settings", "{}"],
            ["--model", "--allowedTools", "Bash(*)"], ["--verbose", "--verbose"],
        ):
            with self.subTest(extra=extra):
                self._run_with_extra_args(extra)


if __name__ == "__main__":
    unittest.main()
