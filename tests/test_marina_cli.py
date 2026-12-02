"""Tests for `marina approve` through scripts/marina/cli.py and bin/marina.

A temporary directory stands in for the kit root (with one copied agent
profile) and holds `.agent-state/demo/tasks/t1/`; the hook subcommand is
checked only for not regressing (tests/test_marina_hooks.py covers it).
"""

from __future__ import annotations

import contextlib
import datetime
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts import locks, state
from scripts.marina import cli, runner
from scripts.marina import envelope as env_mod

KIT_ROOT = Path(__file__).resolve().parent.parent
BIN = KIT_ROOT / "bin" / "marina"
NOW = datetime.datetime(2026, 10, 26, 21, 0, 0, tzinfo=datetime.timezone.utc)
HANDOFF = "stage-1-handoff-template.md"
TEMPLATE = "## Objective\n\nDo it.\n\n## Write scope\n\n`src/`\n\n## Acceptance criteria\n\n1. Works.\n"


def _fake_kit(tmp: str) -> Path:
    kit = Path(tmp) / "kit"
    (kit / ".claude" / "agents").mkdir(parents=True)
    shutil.copy(KIT_ROOT / ".claude" / "agents" / "java-backend.md", kit / ".claude" / "agents")
    task_dir = kit / ".agent-state" / "demo" / "tasks" / "t1"
    task_dir.mkdir(parents=True)
    (task_dir / HANDOFF).write_text(TEMPLATE, encoding="utf-8")
    doc = state.init_state(
        task_dir / "state.toml", project="demo", slug="t1", title="Demo", kit_root=str(kit),
        targets=["/abs/api"], at=NOW,
    )
    doc.envelope = {
        "targets": ["/abs/api"],
        "branches": {"/abs/api": "feat/x"},
        "allowlist": ["Bash(mvn -f /abs/api/pom.xml test)"],
        "review": "each_stage",
        "max_corrections": 1,
        "max_duration": "8h",
        "judge_max_calls": 1,
        "on_pass_with_risks": "stop",
        "stages": [{"role": "java-backend", "handoff": HANDOFF}],
    }
    state.write_state(task_dir / "state.toml", doc)
    return kit


def _state_path(kit: Path) -> Path:
    return kit / ".agent-state" / "demo" / "tasks" / "t1" / "state.toml"


class ApproveCliTests(unittest.TestCase):
    def _run(self, argv: list[str], stdin_text: str = "", *, tty: bool = True) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        code = cli.main(argv, stdin=io.StringIO(stdin_text), stdout=out, stderr=err, isatty=lambda: tty)
        return code, out.getvalue(), err.getvalue()

    def test_approve_via_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            kit = _fake_kit(tmp)
            code, out, err = self._run(["approve", "demo", "t1", "--kit-root", str(kit)], "t1\n")
            self.assertEqual(code, 0, err)
            self.assertIsNotNone(env_mod.envelope_from_doc(state.read_state(_state_path(kit))).approval)

    def test_bad_slug_args_exit_1(self):
        with tempfile.TemporaryDirectory() as tmp:
            kit = _fake_kit(tmp)
            for project, task in (("../x", "t1"), ("demo", "T1"), ("demo", "t1/../t1"), ("", "t1"), ("demo", "t1\n")):
                with self.subTest(project=project, task=task):
                    code, _, err = self._run(["approve", project, task, "--kit-root", str(kit)], "t1\n")
                    self.assertEqual(code, 1)
                    self.assertTrue(err)

    def test_missing_state_exit_1(self):
        with tempfile.TemporaryDirectory() as tmp:
            kit = _fake_kit(tmp)
            code, _, err = self._run(["approve", "demo", "t2", "--kit-root", str(kit)], "t2\n")
            self.assertEqual(code, 1)
            self.assertIn("state.toml", err)

    def test_missing_arguments_exit_1(self):
        with contextlib.redirect_stderr(io.StringIO()):
            code, _, err = self._run(["approve", "demo"])
        self.assertEqual(code, 1)
        self.assertIn("invalid arguments", err)

    def test_hook_still_works(self):
        code, _, _ = self._run(
            ["hook", "require-receipt", "--receipt", "/r", "--handoff", "/h"], '{"stop_hook_active": true}'
        )
        self.assertEqual(code, 0)


class ConfinementCliTests(unittest.TestCase):
    """Plan stage 3: every `<project> <task>` subcommand resolves the canonical task before any I/O.

    Writes that the old code would follow are stubbed (`update_state`,
    `runner.run`, `accept_node`, `spawn`) or point into a missing directory, so
    nothing outside the temporary task can be written even without the check.
    """

    def _main(self, argv: list[str], stdin_text: str = "", **kwargs) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        code = cli.main(argv, stdin=io.StringIO(stdin_text), stdout=out, stderr=err, isatty=lambda: True, **kwargs)
        return code, out.getvalue(), err.getvalue()

    def _symlinked_task(self, tmp: str) -> tuple[Path, Path]:
        kit = _fake_kit(tmp)
        outside = Path(tmp) / "outside"
        outside.mkdir()
        task_dir = _state_path(kit).parent
        task_dir.rename(outside / "t1")
        task_dir.symlink_to(outside / "t1")
        return kit, outside

    def test_every_task_subcommand_refuses_a_symlinked_task(self):
        commands = [["approve"], ["run", "--interval", "1", "--max-duration", "1h"], ["status"], ["stop"],
                    ["watch", "--once"], ["go", "--grace", "0", "--no-watch"], ["accept", "1"]]
        with tempfile.TemporaryDirectory() as tmp:
            kit, outside = self._symlinked_task(tmp)
            before = {p.name: p.read_bytes() for p in (outside / "t1").iterdir()}
            with mock.patch.object(env_mod, "update_state") as writer, \
                    mock.patch.object(runner, "run") as run, \
                    mock.patch.object(cli.accept, "accept_node") as accept_node:
                for command in commands:
                    with self.subTest(command=command[0]):
                        spawns: list = []
                        argv = [command[0], "demo", "t1", "--kit-root", str(kit), *command[1:]]
                        code, _, err = self._main(argv, "t1\n", spawn=lambda *a: spawns.append(a) or 1,
                                                  open_watch=lambda *a: 0)
                        self.assertEqual(code, 1)
                        self.assertIn("symlink", err)
                        self.assertNotIn("Traceback", err)
                        self.assertEqual(spawns, [])
                writer.assert_not_called()
                run.assert_not_called()
                accept_node.assert_not_called()
            self.assertEqual({p.name: p.read_bytes() for p in (outside / "t1").iterdir()}, before)

    def test_broken_symlinked_state_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            kit = _fake_kit(tmp)
            _state_path(kit).unlink()
            _state_path(kit).symlink_to(Path(tmp) / "outside" / "absent.toml")
            code, _, err = self._main(["status", "demo", "t1", "--kit-root", str(kit)])
            self.assertEqual(code, 1)
            self.assertIn("symlink", err)

    def test_approval_never_follows_a_planted_temporary_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            kit = _fake_kit(tmp)
            planted = _state_path(kit).parent / ".state.toml.approve-tmp"
            planted.symlink_to(Path(tmp) / "outside" / "absent" / "x.toml")
            code, _, err = self._main(["approve", "demo", "t1", "--kit-root", str(kit)], "t1\n")
            self.assertEqual(code, 0, err)
            self.assertIsNotNone(env_mod.envelope_from_doc(state.read_state(_state_path(kit))).approval)
            self.assertTrue(planted.is_symlink())
            self.assertFalse(_state_path(kit).is_symlink())
            self.assertEqual(sorted(p.name for p in _state_path(kit).parent.iterdir()),
                             sorted([runner.LOCK_NAME, ".state.lock", ".state.toml.approve-tmp", HANDOFF, "state.toml"]))

    def test_stop_refuses_a_symlinked_stop_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            kit = _fake_kit(tmp)
            task_dir = _state_path(kit).parent
            (task_dir / runner.LOCK_NAME).write_text('{"pid": 1}', encoding="utf-8")
            (task_dir / runner.STOP_NAME).symlink_to(Path(tmp) / "outside" / "absent" / "stop")
            code, _, err = self._main(["stop", "demo", "t1", "--kit-root", str(kit)])
            self.assertEqual(code, 1)
            self.assertIn(runner.STOP_NAME, err)
            self.assertNotIn("Traceback", err)

    def test_go_refuses_a_symlinked_log_before_approving(self):
        with tempfile.TemporaryDirectory() as tmp:
            kit = _fake_kit(tmp)
            (_state_path(kit).parent / runner.LOG_NAME).symlink_to(Path(tmp) / "outside" / "absent" / "log")
            spawns: list = []
            code, _, err = self._main(["go", "demo", "t1", "--kit-root", str(kit), "--grace", "0", "--no-watch"],
                                      spawn=lambda *a: spawns.append(a) or 1)
            self.assertEqual((code, spawns), (1, []))
            self.assertIn(runner.LOG_NAME, err)
            self.assertIsNone(env_mod.envelope_from_doc(state.read_state(_state_path(kit))).approval)

    def test_lock_is_refused_by_status_go_and_stop(self):
        with tempfile.TemporaryDirectory() as tmp:
            kit = _fake_kit(tmp)
            (_state_path(kit).parent / runner.LOCK_NAME).symlink_to("unused")
            for command in ("status", "go", "stop"):
                with self.subTest(command=command), \
                        mock.patch.object(Path, "read_text", side_effect=AssertionError("unexpected text read")), \
                        mock.patch.object(Path, "write_text", side_effect=AssertionError("unexpected text write")), \
                        mock.patch.object(env_mod, "approve_on_dispatch") as approve:
                    args = [command, "demo", "t1", "--kit-root", str(kit)]
                    if command == "go":
                        args.append("--no-watch")
                    spawn = mock.Mock(side_effect=AssertionError("unexpected launch"))
                    code, _, err = self._main(args, spawn=spawn)
                    self.assertEqual(code, 1, err)
                    self.assertIn("symlink", err)
                    approve.assert_not_called()
                    spawn.assert_not_called()

    def test_kit_with_spaces_and_accents_approves(self):
        with tempfile.TemporaryDirectory() as tmp:
            spaced = Path(tmp) / "meu kit — ação"
            spaced.mkdir()
            kit = _fake_kit(str(spaced))
            code, _, err = self._main(["approve", "demo", "t1", "--kit-root", str(kit)], "t1\n")
            self.assertEqual(code, 0, err)
            code, out, err = self._main(["status", "demo", "t1", "--kit-root", str(kit)])
            self.assertEqual(code, 0, err)
            self.assertIn("envelope: approved", out)


class FakeRunnerDeps:
    """Stand-in for runner.default_deps: tests replace runner.run itself."""


class RunStatusStopCliTests(unittest.TestCase):
    def _run(self, argv: list[str], **kwargs) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        code = cli.main(argv, stdin=io.StringIO(""), stdout=out, stderr=err, isatty=lambda: False, **kwargs)
        return code, out.getvalue(), err.getvalue()

    def test_run_requires_interval_and_duration(self):
        with tempfile.TemporaryDirectory() as tmp:
            kit = _fake_kit(tmp)
            with contextlib.redirect_stderr(io.StringIO()):
                for argv in (["run", "demo", "t1", "--kit-root", str(kit)],
                             ["run", "demo", "t1", "--interval", "10", "--kit-root", str(kit)],
                             ["run", "demo", "t1", "--max-duration", "1h", "--kit-root", str(kit)]):
                    with self.subTest(argv=argv):
                        self.assertEqual(self._run(argv)[0], 1)

    def test_run_bad_duration_or_interval(self):
        with tempfile.TemporaryDirectory() as tmp:
            kit = _fake_kit(tmp)
            for interval, duration in (("10", "1d"), ("0", "1h"), ("x", "1h")):
                with self.subTest(interval=interval, duration=duration), contextlib.redirect_stderr(io.StringIO()):
                    code, _, err = self._run(["run", "demo", "t1", "--interval", interval, "--max-duration", duration,
                                              "--kit-root", str(kit)])
                    self.assertEqual(code, 1)
                    self.assertTrue(err)

    def _with_fake_run(self, result=None, raises=None):
        calls = []

        def fake_run(state_path, **kwargs):
            calls.append((state_path, kwargs))
            if raises is not None:
                raise raises
            return result

        return mock.patch.object(runner, "run", fake_run), calls

    def test_run_done_exit_0(self):
        with tempfile.TemporaryDirectory() as tmp:
            kit = _fake_kit(tmp)
            patch, calls = self._with_fake_run(runner.RunResult("done", "", [1, 2], []))
            with patch:
                code, out, _ = self._run(["run", "demo", "t1", "--interval", "15", "--max-duration", "2h",
                                          "--notify-cmd", "notify-send x", "--kit-root", str(kit)],
                                         deps=FakeRunnerDeps())
            self.assertEqual(code, 0)
            self.assertIn("marina run: done", out)
            state_path, kwargs = calls[0]
            self.assertEqual(state_path, _state_path(kit))
            self.assertEqual((kwargs["interval"], kwargs["max_duration"], kwargs["notify_cmd"], kwargs["recover"]),
                             (15.0, 7200, "notify-send x", False))
            self.assertIsInstance(kwargs["deps"], FakeRunnerDeps)

    def test_run_stop_exit_1(self):
        with tempfile.TemporaryDirectory() as tmp:
            kit = _fake_kit(tmp)
            patch, _ = self._with_fake_run(runner.RunResult("stop", "second_fail", [1, 2, 3, 4], []))
            with patch:
                code, out, _ = self._run(["run", "demo", "t1", "--interval", "15", "--max-duration", "2h",
                                          "--kit-root", str(kit)], deps=FakeRunnerDeps())
            self.assertEqual(code, 1)
            self.assertIn("marina run: stop second_fail", out)

    def test_run_refused_when_locked(self):
        with tempfile.TemporaryDirectory() as tmp:
            kit = _fake_kit(tmp)
            patch, _ = self._with_fake_run(raises=runner.RunRefused("lock held"))
            with patch:
                code, _, err = self._run(["run", "demo", "t1", "--interval", "15", "--max-duration", "2h",
                                          "--recover", "--kit-root", str(kit)], deps=FakeRunnerDeps())
            self.assertEqual(code, 1)
            self.assertIn("lock held", err)

    def test_status_prints_nodes(self):
        with tempfile.TemporaryDirectory() as tmp:
            kit = _fake_kit(tmp)
            code, out, _ = self._run(["status", "demo", "t1", "--kit-root", str(kit)])
            self.assertEqual(code, 0)
            self.assertIn("task: t1", out)
            self.assertIn("envelope: not approved", out)
            self.assertEqual(self._run(["status", "demo", "t9", "--kit-root", str(kit)])[0], 1)

    def test_stop_without_run_exit_1(self):
        with tempfile.TemporaryDirectory() as tmp:
            kit = _fake_kit(tmp)
            code, _, err = self._run(["stop", "demo", "t1", "--kit-root", str(kit)])
            self.assertEqual(code, 1)
            self.assertIn("no marina run", err)

    def test_stop_creates_request(self):
        with tempfile.TemporaryDirectory() as tmp:
            kit = _fake_kit(tmp)
            task_dir = _state_path(kit).parent
            owner = locks.RunLock.acquire(task_dir, recover=False, confirm_recover=None)
            try:
                code, out, _ = self._run(["stop", "demo", "t1", "--kit-root", str(kit)])
                self.assertEqual(code, 0)
                self.assertEqual((task_dir / runner.STOP_NAME).read_text().strip(), owner.run_id)
            finally:
                owner.release()


class McpCliTests(unittest.TestCase):
    def test_mcp_subcommand_serves(self):
        with tempfile.TemporaryDirectory() as tmp:
            kit = _fake_kit(tmp)
            stdin = io.StringIO('{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}\n'
                                '{"jsonrpc":"2.0","id":2,"method":"tools/list"}\n')
            out = io.StringIO()
            code = cli.main(["mcp", "--kit-root", str(kit)], stdin=stdin, stdout=out, stderr=io.StringIO())
            self.assertEqual(code, 0)
            ids = [json.loads(line)["id"] for line in out.getvalue().splitlines()]
            self.assertEqual(ids, [1, 2])


class GoCliTests(unittest.TestCase):
    """F7: `marina go` approves on dispatch and starts `marina run` detached."""

    def _go(self, kit: Path, *extra: str, tty: bool = True):
        out, err, spawns = io.StringIO(), io.StringIO(), []
        self.watched = []

        def spawn(argv, cwd, log_path):
            child_lock = locks.RunLock.acquire(_state_path(kit).parent, recover=False, confirm_recover=None)
            child_lock.release()
            spawns.append((list(argv), cwd, log_path))
            return 4321

        def open_watch(state_path, kit_root):
            self.watched.append((state_path, kit_root))
            return 0

        code = cli.main(["go", "demo", "t1", "--kit-root", str(kit), "--grace", "0", *extra],
                        stdin=io.StringIO(""), stdout=out, stderr=err, isatty=lambda: tty, spawn=spawn,
                        open_watch=open_watch)
        return code, out.getvalue(), err.getvalue(), spawns

    def test_go_spawns_run_with_envelope_duration(self):
        with tempfile.TemporaryDirectory() as tmp:
            kit = _fake_kit(tmp)
            code, out, err, spawns = self._go(kit)
            self.assertEqual(code, 0, err)
            argv, cwd, log = spawns[0]
            self.assertEqual(argv, runner.run_argv(kit, "demo", "t1", interval=30, max_duration="8h", notify_cmd=None))
            self.assertEqual((cwd, log), (kit, _state_path(kit).parent / runner.LOG_NAME))
            self.assertIsNotNone(env_mod.envelope_from_doc(state.read_state(_state_path(kit))).approval)
            self.assertIn("pid 4321", out)
            self.assertIn("marina status demo t1", out)

    def test_go_passes_options(self):
        with tempfile.TemporaryDirectory() as tmp:
            kit = _fake_kit(tmp)
            code, _, err, spawns = self._go(kit, "--interval", "5", "--max-duration", "1h", "--notify-cmd", "x y")
            self.assertEqual(code, 0, err)
            self.assertEqual(spawns[0][0], runner.run_argv(kit, "demo", "t1", interval=5, max_duration="1h",
                                                           notify_cmd="x y"))

    def test_go_with_live_lock_does_not_spawn(self):
        with tempfile.TemporaryDirectory() as tmp:
            kit = _fake_kit(tmp)
            lock = _state_path(kit).parent / runner.LOCK_NAME
            lock.write_text(json.dumps({"pid": os.getpid(), "started_at": "x"}), encoding="utf-8")
            code, out, _, spawns = self._go(kit)
            self.assertEqual((code, spawns), (0, []))
            self.assertIn("already in progress", out)
            self.assertIsNone(env_mod.envelope_from_doc(state.read_state(_state_path(kit))).approval)

    def test_go_refusal_does_not_spawn(self):
        with tempfile.TemporaryDirectory() as tmp:
            kit = _fake_kit(tmp)
            code, _, err, spawns = self._go(kit, tty=False)
            self.assertEqual((code, spawns), (1, []))
            self.assertIn("interactive terminal", err)

    def test_go_opens_watch(self):
        with tempfile.TemporaryDirectory() as tmp:
            kit = _fake_kit(tmp)
            self.assertEqual(self._go(kit)[0], 0)
            self.assertEqual(self.watched, [(_state_path(kit), kit)])

    def test_go_no_watch(self):
        with tempfile.TemporaryDirectory() as tmp:
            kit = _fake_kit(tmp)
            self.assertEqual(self._go(kit, "--no-watch")[0], 0)
            self.assertEqual(self.watched, [])

    def test_cli_watch_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            kit = _fake_kit(tmp)
            out, err = io.StringIO(), io.StringIO()
            with mock.patch.object(cli.watch, "default_watch_deps") as deps:
                deps.return_value = cli.watch.WatchDeps(
                    list_sessions=lambda: [], now=lambda: NOW, monotonic=lambda: 0.0, pid_alive=lambda pid: False,
                    projects_root=Path(tmp), terminal_width=lambda: 100)
                code = cli.main(["watch", "demo", "t1", "--kit-root", str(kit), "--once"], stdin=io.StringIO(""),
                                stdout=out, stderr=err, isatty=lambda: True)
            self.assertEqual(code, 0, err.getvalue())
            self.assertIn("marina · t1", out.getvalue())

    def test_go_bad_options(self):
        with tempfile.TemporaryDirectory() as tmp:
            kit = _fake_kit(tmp)
            for extra in (("--interval", "0"), ("--max-duration", "1d"), ("--grace", "-1")):
                with self.subTest(extra=extra):
                    code, _, _, spawns = self._go(kit, *extra)
                    self.assertEqual((code, spawns), (1, []))


class BinWrapperTests(unittest.TestCase):
    def test_bin_wrapper_is_executable(self):
        self.assertTrue(os.access(BIN, os.X_OK))

    def test_bin_wrapper_help(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = subprocess.run(
                [str(BIN), "--help"], cwd=tmp, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30
            )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        for command in ("approve", "go", "watch", "run", "status", "stop", "mcp"):
            self.assertIn(command, proc.stdout)

    def test_bin_wrapper_refuses_without_tty(self):
        with tempfile.TemporaryDirectory() as tmp:
            kit = _fake_kit(tmp)
            before = _state_path(kit).read_bytes()
            proc = subprocess.run(
                [str(BIN), "approve", "demo", "t1", "--kit-root", str(kit)], cwd=tmp, stdin=subprocess.DEVNULL,
                capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(proc.returncode, 1)
            self.assertIn("interactive terminal", proc.stderr)
            self.assertEqual(_state_path(kit).read_bytes(), before)


class AcceptCliTests(unittest.TestCase):
    def _accept(self, kit: Path, result, nn: str = "1") -> tuple[int, str, str, list]:
        from scripts.marina import accept

        calls = []

        def fake_accept(state_path, nn, **kwargs):
            calls.append((state_path, nn, kwargs))
            return result

        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(accept, "accept_node", fake_accept):
            code = cli.main(["accept", "demo", "t1", nn, "--kit-root", str(kit)], stdin=io.StringIO(""),
                            stdout=out, stderr=err, deps=FakeRunnerDeps())
        return code, out.getvalue(), err.getvalue(), calls

    def test_accepted_prints_each_transition_and_exits_0(self):
        from scripts.marina import accept

        with tempfile.TemporaryDirectory() as tmp:
            kit = _fake_kit(tmp)
            result = accept.AcceptResult(["finished", "receipt_received", "receipt_validated", "accepted"],
                                         "accepted", None)
            with mock.patch.object(accept, "deps_from_runner", lambda deps: "accept-deps"):
                code, out, _, calls = self._accept(kit, result)
            self.assertEqual(code, 0)
            self.assertEqual(out.splitlines(), ["nn=01 -> finished", "nn=01 -> receipt_received",
                                                "nn=01 -> receipt_validated", "nn=01 -> accepted"])
            state_path, nn, kwargs = calls[0]
            self.assertEqual((state_path, nn, kwargs["kit_root"], kwargs["deps"]),
                             (_state_path(kit), 1, kit, "accept-deps"))

    def test_refusal_prints_reason_and_exits_1(self):
        from scripts.marina import accept

        with tempfile.TemporaryDirectory() as tmp:
            kit = _fake_kit(tmp)
            with mock.patch.object(accept, "deps_from_runner", lambda deps: None):
                code, out, _, _ = self._accept(kit, accept.AcceptResult([], "working", "session still working"))
            self.assertEqual(code, 1)
            self.assertEqual(out.splitlines(), ["refused: session still working"])

    def test_other_closed_state_exits_1(self):
        from scripts.marina import accept

        with tempfile.TemporaryDirectory() as tmp:
            kit = _fake_kit(tmp)
            with mock.patch.object(accept, "deps_from_runner", lambda deps: None):
                code, out, _, _ = self._accept(kit, accept.AcceptResult(["closed_pending"], "closed_pending", None))
            self.assertEqual(code, 1)
            self.assertEqual(out.splitlines(), ["nn=01 -> closed_pending"])

    def test_usage_limit_is_shown(self):
        from scripts.marina import accept, usage_limit

        with tempfile.TemporaryDirectory() as tmp:
            kit = _fake_kit(tmp)
            limit = usage_limit.UsageLimit("7:50pm (America/Sao_Paulo)", NOW)
            unparsed = usage_limit.UsageLimit("7:50pm (Mars/Olympus)", None)
            with mock.patch.object(accept, "deps_from_runner", lambda deps: None):
                code, out, _, _ = self._accept(kit, accept.AcceptResult(
                    ["finished", "receipt_missing"], "receipt_missing", None, limit))
                _, out2, _, _ = self._accept(kit, accept.AcceptResult(
                    ["receipt_missing"], "receipt_missing", None, unparsed))
            self.assertEqual(code, 1)
            self.assertEqual(out.splitlines(), ["nn=01 -> finished", "nn=01 -> receipt_missing",
                                                "usage limit, resets 7:50pm (America/Sao_Paulo)"])
            self.assertEqual(out2.splitlines()[-1], "usage limit, resets 7:50pm (Mars/Olympus) (unparsed)")

    def test_notify_help_names_the_environment(self):
        with contextlib.redirect_stdout(io.StringIO()) as out, self.assertRaises(SystemExit):
            cli._parser().parse_args(["run", "--help"])
        self.assertIn("MARINA_EVENT", " ".join(out.getvalue().split()))

    def test_bad_nn_exit_1(self):
        with tempfile.TemporaryDirectory() as tmp:
            kit = _fake_kit(tmp)
            with contextlib.redirect_stderr(io.StringIO()):
                code = cli.main(["accept", "demo", "t1", "x", "--kit-root", str(kit)], stdin=io.StringIO(""),
                                stdout=io.StringIO(), stderr=io.StringIO())
            self.assertEqual(code, 1)


if __name__ == "__main__":
    unittest.main()
