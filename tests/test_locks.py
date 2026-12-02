import multiprocessing
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts import locks, state


def _add(path, entered, proceed, contended=None):
    def mutate(doc):
        if entered is not None:
            entered.send(True)
            if not proceed.poll(10):
                raise TimeoutError("test did not release writer")
            proceed.recv()
        state.add_assignment(doc, role="kit-tooling", type_="implementação",
                             edge="inicia", predecessor=0, targets=[])
    if contended is None:
        state.update_state(path, mutate)
        return

    lock = locks.task_lock
    reported = False

    def wait(seconds):
        nonlocal reported
        if not reported:
            contended.send(True)
            reported = True
        # The retry is driven by the parent after the first writer has exited.
        if not proceed.poll(10):
            raise TimeoutError("test did not release contending writer")
        proceed.recv()

    with mock.patch.object(locks, "task_lock", lambda directory, **kw: lock(directory, sleep=wait, **kw)):
        state.update_state(path, mutate)


def _initialize(path, title, ready, go, outcome):
    doc = state.init_state(path, project="p", slug="t", title=title, kit_root=str(path.parent), targets=[])
    ready.send(True)
    if not go.poll(10):
        raise TimeoutError("test did not release initializer")
    go.recv()
    try:
        state.create_state(path, doc)
    except state.StateError:
        outcome.send((title, False))
    else:
        outcome.send((title, True))


def _exit_under_lock(path, entered, proceed):
    from scripts.locks import task_lock
    with task_lock(path):
        entered.send(True)
        if proceed.poll(10):
            proceed.recv()
            os._exit(23)
        raise TimeoutError("test did not release writer")


def _recover_run(directory, entered, proceed):
    def confirm(holder):
        entered.send(holder.run_id)
        return proceed.poll(10) and proceed.recv()

    lock = locks.RunLock.acquire(directory, recover=True, confirm_recover=confirm)
    lock.release()


class LocksTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.path = self.directory / "state.toml"

    def test_admission_lock_keeps_directory_as_the_only_lock_inode(self):
        namespace = self.directory / ".agent-state"
        namespace.mkdir()
        with locks.admission_lock(self.directory):
            self.assertEqual(list(namespace.iterdir()), [])
        self.assertEqual(list(self.directory.iterdir()), [namespace])

    def test_run_lock_preserves_its_inode_and_releases_only_its_owner(self):
        owner = locks.RunLock.acquire(self.directory, recover=False, confirm_recover=None)
        self.addCleanup(owner.release)
        path = self.directory / ".marina-run.lock"
        inode = path.stat().st_ino
        self.assertTrue(locks.RunLock.holder(self.directory).live)
        with self.assertRaises(locks.LockUnavailable):
            locks.RunLock.acquire(self.directory, recover=True, confirm_recover=lambda _: True)
        owner.release()
        self.assertEqual(path.stat().st_ino, inode)
        self.assertFalse(locks.RunLock.holder(self.directory).live)

    def test_two_recoveries_cannot_both_acquire_the_same_orphan(self):
        path = self.directory / locks.RUN_LOCK_NAME
        path.write_text('{"pid": 1, "started_at": "old", "run_id": "orphan"}', encoding="utf-8")
        inode = path.stat().st_ino
        context = multiprocessing.get_context("spawn")
        entered, ready = context.Pipe(duplex=False)
        proceed, release = context.Pipe(duplex=False)
        winner = self._start(context, _recover_run, (self.directory, ready, proceed))
        self.assertTrue(entered.poll(10))
        self.assertEqual(entered.recv(), "orphan")
        with self.assertRaises(locks.LockUnavailable):
            locks.RunLock.acquire(self.directory, recover=True, confirm_recover=lambda _: True)
        release.send(True)
        winner.join(5)
        self.assertEqual(winner.exitcode, 0)
        self.assertEqual(path.stat().st_ino, inode)
        self.assertEqual(path.read_bytes(), b"")

    def test_failed_recovery_preserves_previous_owner_metadata(self):
        path = self.directory / locks.RUN_LOCK_NAME
        old = b'{"pid": 1, "started_at": "old", "run_id": "orphan"}'
        path.write_bytes(old)
        with self.assertRaises(locks.LockUnavailable):
            locks.RunLock.acquire(self.directory, recover=True, confirm_recover=lambda _: False)
        self.assertEqual(path.read_bytes(), old)

    def test_orphan_is_unavailable_until_recovery_publishes_its_own_generation(self):
        path = self.directory / locks.RUN_LOCK_NAME
        path.write_text(f'{{"pid": {os.getpid()}, "started_at": "old", "run_id": "orphan"}}', encoding="utf-8")
        marker = self.directory / ".marina-run.ready"
        marker.write_text("orphan", encoding="ascii")

        def confirm(previous):
            self.assertEqual(previous.run_id, "orphan")
            with locks.task_lock(self.directory):
                self.assertFalse(locks.RunLock.holder(self.directory).live)
            return True

        with locks.run_guard(self.directory, run=True, recover=True, confirm_recover=confirm) as owner:
            holder = locks.RunLock.holder(self.directory)
            self.assertTrue(holder.live)
            self.assertEqual(holder.run_id, owner.run_id)
        self.assertFalse(marker.exists())

    def test_release_never_clears_a_replaced_inode(self):
        owner = locks.RunLock.acquire(self.directory, recover=False, confirm_recover=None)
        self.addCleanup(owner.release)
        path = self.directory / locks.RUN_LOCK_NAME
        path.rename(self.directory / "original")
        path.write_text("replacement", encoding="utf-8")
        with self.assertRaises(locks.LockUnavailable):
            owner.release()
        self.assertEqual(path.read_text(), "replacement")

    def test_incapable_backend_refuses_run_and_admission(self):
        (self.directory / ".agent-state").mkdir()
        with mock.patch.object(locks, "fcntl", None):
            with self.assertRaises(locks.LockUnavailable):
                locks.RunLock.acquire(self.directory, recover=False, confirm_recover=None)
            with self.assertRaises(locks.LockUnavailable), locks.admission_lock(self.directory):
                self.fail("admission proceeded without a lock")
        self.assertFalse((self.directory / locks.RUN_LOCK_NAME).exists())

    def test_failure_before_replace_keeps_old_snapshot_and_cleans_temporary(self):
        from scripts import locks
        self.path.write_text("old", encoding="utf-8")
        with mock.patch.object(locks.os, "replace", side_effect=OSError("fixture")):
            with self.assertRaises(OSError):
                locks.atomic_write_text(self.path, "new", within=self.directory)
        self.assertEqual(self.path.read_text(encoding="utf-8"), "old")
        self.assertEqual(list(self.directory.iterdir()), [self.path])

    def test_existing_reader_sees_complete_old_snapshot_across_replace(self):
        from scripts.locks import atomic_write_text
        old, new = "old\n" * 10000, "new\n" * 10000
        atomic_write_text(self.path, old, within=self.directory)
        self.assertFalse(stat.S_IMODE(self.path.stat().st_mode) & 0o077)
        self.path.chmod(0o640)
        with self.path.open(encoding="utf-8") as reader:
            self.assertEqual(reader.readline(), "old\n")
            atomic_write_text(self.path, new, within=self.directory)
            self.assertEqual("old\n" + reader.read(), old)
        self.assertEqual(self.path.read_text(encoding="utf-8"), new)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o640)

    def _init(self):
        doc = state.init_state(self.path, project="p", slug="t", title="T",
                               kit_root=str(self.directory), targets=[])
        state.write_state(self.path, doc)

    def _start(self, context, target, args):
        process = context.Process(target=target, args=args)
        process.start()
        self.addCleanup(self._cleanup, process)
        return process

    @staticmethod
    def _cleanup(process):
        if process.is_alive():
            process.terminate()
        process.join(10)
        process.close()

    def test_two_processes_keep_assignments_events_and_next_nn(self):
        self._init()
        ctx = multiprocessing.get_context("spawn")
        entered, send_entered = ctx.Pipe(duplex=False)
        receive_release, release = ctx.Pipe(duplex=False)
        first = self._start(ctx, _add, (self.path, send_entered, receive_release))
        self.assertTrue(entered.poll(10))
        self.assertTrue(entered.recv())
        contended, send_contended = ctx.Pipe(duplex=False)
        retry, send_retry = ctx.Pipe(duplex=False)
        second = self._start(ctx, _add, (self.path, None, retry, send_contended))
        self.assertTrue(contended.poll(10))
        self.assertTrue(contended.recv())
        release.send(True)
        first.join(10)
        self.assertEqual(first.exitcode, 0)
        send_retry.send(True)
        second.join(10)
        self.assertEqual(second.exitcode, 0)
        doc = state.read_state(self.path)
        self.assertEqual(doc.task.next_nn, 3)
        self.assertEqual([(a.nn, a.events[-1].to) for a in doc.assignments],
                         [(1, "reserved"), (2, "reserved")])

    def test_two_initializers_cannot_overwrite_the_first_publication(self):
        ctx = multiprocessing.get_context("spawn")
        participants = []
        for title in ("One", "Two"):
            ready, send_ready = ctx.Pipe(duplex=False)
            go, send_go = ctx.Pipe(duplex=False)
            outcome, send_outcome = ctx.Pipe(duplex=False)
            self._start(ctx, _initialize, (self.path, title, send_ready, go, send_outcome))
            participants.append((ready, send_go, outcome))
        for ready, _, _ in participants:
            self.assertTrue(ready.poll(10))
            self.assertTrue(ready.recv())
        for _, go, _ in participants:
            go.send(True)
        successes = []
        for _, _, outcome in participants:
            self.assertTrue(outcome.poll(10))
            title, written = outcome.recv()
            if written:
                successes.append(title)
        self.assertEqual(successes, [state.read_state(self.path).task.title])

    def test_nested_transaction_refused_and_noop_does_not_publish(self):
        from scripts import locks
        self._init()
        with self.assertRaises(locks.LockUnavailable):
            state.update_state(self.path, lambda doc: state.update_state(self.path, lambda fresh: None))
        with mock.patch.object(locks.os, "replace", side_effect=AssertionError("no change")):
            self.assertEqual(state.update_state(self.path, lambda doc: 42), 42)

    def test_abrupt_exit_releases_persistent_lock(self):
        from scripts.locks import LockTimeout, task_lock
        ctx = multiprocessing.get_context("spawn")
        entered, send_entered = ctx.Pipe(duplex=False)
        receive_release, release = ctx.Pipe(duplex=False)
        child = self._start(ctx, _exit_under_lock, (self.directory, send_entered, receive_release))
        self.assertTrue(entered.poll(10))
        self.assertTrue(entered.recv())
        ticks = iter([0, 2])
        with self.assertRaises(LockTimeout), task_lock(self.directory, timeout=1, monotonic=lambda: next(ticks)):
            self.fail("captured a lock held by another process")
        inode = (self.directory / ".state.lock").stat().st_ino
        release.send(True)
        child.join(10)
        self.assertEqual(child.exitcode, 23)
        with task_lock(self.directory):
            self.assertEqual((self.directory / ".state.lock").stat().st_ino, inode)

    def test_missing_backend_refuses_mutation_but_read_still_works(self):
        from scripts import locks
        self._init()
        with mock.patch.object(locks, "fcntl", None):
            self.assertEqual(state.read_state(self.path).task.title, "T")
            with self.assertRaises(locks.LockUnavailable):
                state.update_state(self.path, lambda doc: self.fail("mutation ran"))
        self.assertFalse((self.directory / ".state.lock").exists())
