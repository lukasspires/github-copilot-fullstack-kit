"""Test snapshots and watch key handling with a stub terminal."""

from __future__ import annotations

import datetime
import io
import os
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

import scripts.state as st
from scripts import common, locks
from scripts.marina import envelope as env_mod
from scripts.marina import progress, runner, watch

AT = datetime.datetime(2026, 10, 28, 21, 0, 0, tzinfo=datetime.timezone.utc)
TEMPLATE = "## Objective\n\nDo it.\n\n## Write scope\n\n- `src/`\n\n## Acceptance criteria\n\n1. Works.\n"


def _fixture(tmp: str) -> tuple[Path, Path]:
    kit = Path(tmp) / "kit"
    task_dir = kit / ".agent-state" / "demo" / "tasks" / "t1"
    task_dir.mkdir(parents=True)
    (task_dir / "stage-1-handoff-template.md").write_text(TEMPLATE, encoding="utf-8")
    doc = st.init_state(task_dir / "state.toml", project="demo", slug="t1", title="Demo", kit_root=str(kit),
                        targets=["/abs/api"], at=AT)
    doc.envelope = {"targets": ["/abs/api"], "branches": {"/abs/api": "feat/x"},
                    "allowlist": ["Bash(test -d /abs/api)"], "review": "each_stage", "max_corrections": 1,
                    "max_duration": "2h", "judge_max_calls": 1, "on_pass_with_risks": "accept",
                    "stages": [{"role": "java-backend", "handoff": "stage-1-handoff-template.md"}]}
    st.write_state(task_dir / "state.toml", doc)
    (kit / ".agent-state" / "other" / "tasks" / "broken").mkdir(parents=True)
    (kit / ".agent-state" / "other" / "tasks" / "broken" / "state.toml").write_text("not toml [", encoding="utf-8")
    return kit, task_dir / "state.toml"


def _deps(tmp: str, *, sessions=None, error: Exception | None = None) -> watch.WatchDeps:
    def list_sessions():
        if error is not None:
            raise error
        return sessions or []

    return watch.WatchDeps(list_sessions=list_sessions, now=lambda: AT, monotonic=lambda: 0.0,
                           pid_alive=lambda pid: False, projects_root=Path(tmp), terminal_width=lambda: 100)


@contextmanager
def _track_reads(observed: Path):
    original_open = Path.open
    sizes: list[int] = []

    @contextmanager
    def counted_open(path, *args, **kwargs):
        with original_open(path, *args, **kwargs) as file:
            reader = mock.Mock(wraps=file)

            def read(*args):
                data = file.read(*args)
                sizes.append(len(data.encode("utf-8") if isinstance(data, str) else data))
                return data

            reader.read.side_effect = read
            yield reader

    def open_path(path, *args, **kwargs):
        opener = counted_open if path == observed else original_open
        return opener(path, *args, **kwargs)

    with mock.patch.object(Path, "open", open_path):
        yield sizes


class WatchRedrawTests(unittest.TestCase):
    def test_redraw_reuses_state_and_history_until_their_refresh(self):
        with tempfile.TemporaryDirectory() as tmp:
            kit, state_path = _fixture(tmp)
            past = state_path.parent.parent / "old" / "state.toml"
            past.parent.mkdir()
            doc = st.init_state(past, project="demo", slug="old", title="Older", kit_root=str(kit),
                                targets=["/abs/api"], at=AT)
            st.write_state(past, doc)
            clock = 0.0
            deps = _deps(tmp)
            deps.monotonic = lambda: clock
            deps.list_sessions = mock.Mock(return_value=[])
            source = watch._Source(state_path, kit, deps, 10)
            with (_track_reads(state_path) as active_bytes,
                  mock.patch.object(watch, "read_state", wraps=st.read_state) as read,
                  mock.patch.object(progress, "duration_stats", wraps=progress.duration_stats) as stats):
                first = source.view()
                self.assertGreater(sum(active_bytes), 0)
                active_bytes.clear()
                for clock in (1.0, 10.0, 59.0, 60.0):
                    self.assertEqual(source.view(), first)
                self.assertEqual(sum(active_bytes), 0)
                self.assertEqual(stats.call_count, 1)
                self.assertEqual(sum(call.args == (past,) for call in read.call_args_list), 1)
                self.assertEqual(deps.list_sessions.call_count, 3)
                past.unlink()
                clock = 119.0
                self.assertEqual(source.view(), first)
                self.assertEqual(stats.call_count, 1)
                clock = 120.0
                self.assertEqual(source.view(), first)
                self.assertEqual(stats.call_count, 2)

    def test_state_replacement_with_same_size_and_mtime_is_visible(self):
        with tempfile.TemporaryDirectory() as tmp:
            kit, state_path = _fixture(tmp)
            source = watch._Source(state_path, kit, _deps(tmp), 10)
            self.assertEqual(source.view().title, "Demo")
            stamp = state_path.stat()
            replacement = state_path.with_suffix(".replacement")
            replacement.write_bytes(state_path.read_bytes().replace(b'"Demo"', b'"Novo"'))
            os.utime(replacement, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            replacement.replace(state_path)
            self.assertEqual(source.view().title, "Novo")

    def test_ledger_reads_only_appended_bytes_and_counts_partial_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            kit, state_path = _fixture(tmp)
            ledger = state_path.parent / runner.JUDGE_LEDGER
            initial = b'{}\n\n{"partial":'
            ledger.write_bytes(initial)
            source = watch._Source(state_path, kit, _deps(tmp), 10)
            with _track_reads(ledger) as sizes:
                self.assertEqual(source.view().judge, "2/1")
                self.assertEqual(sum(sizes), len(initial))
                sizes.clear()
                self.assertEqual(source.view().judge, "2/1")
                self.assertEqual(sum(sizes), 0)
                suffix = '"ação"}\n\u00a0\n{}'.encode("utf-8")
                with ledger.open("ab") as file:
                    file.write(suffix)
                self.assertEqual(source.view().judge, "3/1")
                self.assertEqual(sum(sizes), len(suffix))

    def test_ledger_resets_after_rotation_truncation_or_unreadable_entry(self):
        with tempfile.TemporaryDirectory() as tmp:
            kit, state_path = _fixture(tmp)
            source = watch._Source(state_path, kit, _deps(tmp), 10)
            ledger = state_path.parent / runner.JUDGE_LEDGER
            ledger.write_bytes(b"a\nb\nc\n")
            self.assertEqual(source.view().judge, "3/1")
            stamp = ledger.stat()
            replacement = ledger.with_suffix(".replacement")
            replacement.write_bytes(b" \nabc\n")
            os.utime(replacement, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            replacement.replace(ledger)
            self.assertEqual(source.view().judge, "1/1")
            ledger.write_bytes(b"x\ny")
            self.assertEqual(source.view().judge, "2/1")
            ledger.write_bytes(b"\xff")
            self.assertEqual(source.view().judge, "0/1")
            ledger.write_bytes(b"\xc3")
            self.assertEqual(source.view().judge, "0/1")
            with ledger.open("ab") as file:
                file.write(b"\xa7")
            self.assertEqual(source.view().judge, "1/1")
            ledger.unlink()
            self.assertEqual(source.view().judge, "0/1")

    def test_log_of_16_mib_reads_at_most_64_kib_per_view(self):
        with tempfile.TemporaryDirectory() as tmp:
            kit, state_path = _fixture(tmp)
            log = state_path.parent / runner.LOG_NAME
            ending = "Última ação\n  detalhe\n".encode("utf-8")
            with log.open("wb") as file:
                file.seek(16 * 1024 * 1024 - len(ending) - 1)
                file.write(b"\n" + ending)
            source = watch._Source(state_path, kit, _deps(tmp), 10)
            with _track_reads(log) as sizes:
                for _ in range(2):
                    self.assertEqual(source.view().last_log, "Última ação")
                    self.assertGreater(sum(sizes), 0)
                    self.assertLessEqual(sum(sizes), 64 * 1024)
                    sizes.clear()


class WatchOnceTests(unittest.TestCase):
    def _run(self, tmp: str, *, once=True, tty=True, **deps_kw) -> tuple[int, str, Path]:
        kit, state_path = _fixture(tmp)
        out = io.StringIO()
        code = watch.run_watch(state_path, kit_root=kit, once=once, stdout=out, isatty=lambda: tty,
                               manager_interval=10, deps=_deps(tmp, **deps_kw))
        return code, out.getvalue(), state_path

    def test_once_prints_snapshot_and_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            kit, state_path = _fixture(tmp)
            before = {p: p.stat().st_mtime_ns for p in kit.rglob("*") if p.is_file()}
            out = io.StringIO()
            code = watch.run_watch(state_path, kit_root=kit, once=True, stdout=out, isatty=lambda: True,
                                   manager_interval=10, deps=_deps(tmp))
            after = {p: p.stat().st_mtime_ns for p in kit.rglob("*") if p.is_file()}
        self.assertEqual(code, 0)
        self.assertEqual(before, after)
        self.assertIn("marina · t1 — Demo", out.getvalue())
        self.assertIn("envelope: não aprovado", out.getvalue())
        self.assertIn("próxima etapa: java-backend", out.getvalue())

    def test_no_tty_falls_back_to_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, out, _ = self._run(tmp, once=False, tty=False)
        self.assertEqual(code, 0)
        self.assertIn("etapas planejadas", out)

    def test_manager_unavailable_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, out, _ = self._run(tmp, error=common.ManagerUnavailable("no claude"))
        self.assertEqual(code, 0)
        self.assertIn("manager indisponível", out)

    def test_history_skips_unreadable_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            kit, _ = _fixture(tmp)
            self.assertEqual([d.task.slug for d in watch._history(kit)], ["t1"])

    def test_history_skips_rejected_neighbor_without_reading_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            kit, own = _fixture(tmp)
            sibling = own.parent.parent / "t2" / "state.toml"
            sibling.parent.mkdir()
            sibling.symlink_to("unused")

            def read_legitimate(path):
                if path == sibling:
                    raise AssertionError("unexpected sibling read")
                return st.read_state(path)

            with mock.patch.object(watch, "read_state", side_effect=read_legitimate):
                self.assertEqual([doc.task.slug for doc in watch._history(kit)], ["t1"])

    def test_watch_stop_key_reports_a_refused_stop_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            kit, state_path = _fixture(tmp)
            source = watch._Source(state_path, kit, _deps(tmp), 10)
            screen = mock.Mock()
            screen.getmaxyx.return_value = (20, 100)
            screen.getch.side_effect = [ord("s"), ord("q")]
            (state_path.parent / runner.STOP_NAME).symlink_to("unused")
            with locks.run_guard(state_path.parent, run=True), mock.patch.dict("sys.modules", {"curses": mock.Mock()}):
                code = watch._loop(screen, source)
            self.assertEqual(code, 0)
            self.assertTrue(any("symlink" in call.args[2] for call in screen.addstr.call_args_list))
            self.assertFalse((state_path.parent / "unused").exists())

    def test_stop_key_addresses_the_last_rendered_run_even_after_handoff(self):
        with tempfile.TemporaryDirectory() as tmp:
            kit, state_path = _fixture(tmp)
            lock_args = {"recover": False, "confirm_recover": None, "now": lambda: AT}
            first = locks.RunLock.acquire(state_path.parent, **lock_args)
            source = watch._Source(state_path, kit, _deps(tmp), 10)
            screen = mock.Mock()
            screen.getmaxyx.return_value = (20, 100)
            next_run = None

            def getch():
                nonlocal next_run
                if next_run is None:
                    first.release()
                    next_run = locks.RunLock.acquire(state_path.parent, **lock_args)
                    return ord("s")
                return ord("q")

            screen.getch.side_effect = getch
            try:
                with mock.patch.dict("sys.modules", {"curses": mock.Mock()}):
                    self.assertEqual(watch._loop(screen, source), 0)
                self.assertFalse((state_path.parent / runner.STOP_NAME).exists())
                self.assertTrue(any("a run exibida já terminou ou mudou" in call.args[2]
                                    for call in screen.addstr.call_args_list))
            finally:
                first.release()
                if next_run is not None:
                    next_run.release()


if __name__ == "__main__":
    unittest.main()


class UnreadableStateTests(unittest.TestCase):
    """Review finding E: a malformed envelope or a state.toml caught mid-write
    must never crash the view with a traceback."""

    def test_once_with_unreadable_state_reports_and_exits_1(self):
        with tempfile.TemporaryDirectory() as tmp:
            kit, state_path = _fixture(tmp)
            state_path.write_text("schema = 1\n[task\n", encoding="utf-8")
            out = io.StringIO()
            code = watch.run_watch(state_path, kit_root=kit, once=True, stdout=out, isatty=lambda: True,
                                   manager_interval=10, deps=_deps(tmp))
        self.assertEqual(code, 1)
        self.assertIn("não consegui ler o estado", out.getvalue())

    def test_malformed_max_duration_does_not_crash(self):
        with tempfile.TemporaryDirectory() as tmp:
            kit, state_path = _fixture(tmp)
            doc = st.read_state(state_path)
            doc.envelope["max_duration"] = "1d"
            st.write_state(state_path, doc)
            (state_path.parent / ".marina-run.lock").write_text('{"pid": 1, "started_at": "2026-10-28T21:00:00+00:00"}',
                                                                encoding="utf-8")
            out = io.StringIO()
            code = watch.run_watch(state_path, kit_root=kit, once=True, stdout=out, isatty=lambda: True,
                                   manager_interval=10, deps=_deps(tmp))
        self.assertEqual(code, 0)
        self.assertIn("marina · t1", out.getvalue())

    def test_source_keeps_last_screen_when_state_turns_unreadable(self):
        with tempfile.TemporaryDirectory() as tmp:
            kit, state_path = _fixture(tmp)
            source = watch._Source(state_path, kit, _deps(tmp), 10)
            before = state_path.read_bytes()
            first = source.lines(100)
            state_path.write_text("half written [", encoding="utf-8")
            second = source.lines(100)
            state_path.write_bytes(before.replace(b'"Demo"', b'"Novo"'))
            third = source.lines(100)
        self.assertEqual(second[: len(first)], first)
        self.assertIn("aviso:", second[-1])
        self.assertIn("marina · t1 — Novo", third[0])
        self.assertFalse(any("aviso:" in line for line in third))

    def test_source_keeps_last_screen_on_read_permission_error_with_same_fingerprint(self):
        with tempfile.TemporaryDirectory() as tmp:
            kit, state_path = _fixture(tmp)
            source = watch._Source(state_path, kit, _deps(tmp), 10)
            first = source.lines(100)
            with (mock.patch.object(watch.os, "access", return_value=False),
                  mock.patch.object(watch, "read_state", side_effect=PermissionError("read denied"))):
                unavailable = source.lines(100)
            self.assertEqual(unavailable[:-1], first)
            self.assertIn("aviso: estado ilegível", unavailable[-1])
            self.assertEqual(source.lines(100), first)
