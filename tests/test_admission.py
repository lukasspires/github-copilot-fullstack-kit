"""Admission and target identity regressions using isolated task state."""

import concurrent.futures
import datetime
import multiprocessing
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts import admission, locks, state, task_paths


AT = datetime.datetime(2026, 11, 26, tzinfo=datetime.timezone.utc)


def reserve(kit, path, target, sessions=()):
    return admission.admit_node(
        path, kit_root=kit, role="kit-tooling", type_="implementação", edge="inicia",
        predecessor=0, targets=[str(target)], allowlist=[], sessions=None if sessions is None else list(sessions),
        manager_error="fixture manager offline" if sessions is None else None, platform="claude",
        reason="", git_diff_acknowledged=True, user_decided=False, by="fixture", note="", at=AT,
    )


def _compete(kit, path, target, barrier, outcomes):
    barrier.wait(timeout=10)
    outcomes.put(reserve(kit, path, target).allowed)


class AdmissionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.kit = Path(tmp.name)
        self.target = self.kit / "repo"
        self.target.mkdir()

    def task(self, project):
        path = task_paths.task_state_path(self.kit, project, "same-slug")
        path.parent.mkdir(parents=True)
        doc = state.init_state(path, project=project, slug="same-slug", title="Fixture",
                               kit_root=str(self.kit), targets=[str(self.target)], at=AT)
        state.write_state(path, doc)
        return path

    def test_contending_tasks_admit_one_reservation(self):
        paths = [self.task("one"), self.task("two")]
        context = multiprocessing.get_context("spawn")
        barrier, outcomes = context.Barrier(2), context.Queue()
        self.addCleanup(outcomes.close)
        children = [context.Process(target=_compete, args=(self.kit, path, self.target, barrier, outcomes))
                    for path in paths]
        for process in children:
            process.start()
        try:
            self.assertCountEqual([outcomes.get(timeout=10) for _ in children], [False, True])
            self.assertEqual(sum(len(state.read_state(path).assignments) for path in paths), 1)
        finally:
            for process in children:
                process.join(5)
                if process.is_alive():
                    process.kill()
                    process.join()

    def test_overlapping_alias_is_refused_but_disjoint_target_is_admitted(self):
        one, two = self.task("one"), self.task("two")
        alias = self.kit / "alias"
        alias.symlink_to(self.target, target_is_directory=True)
        nested = alias / "nested"
        self.assertTrue(reserve(self.kit, one, str(self.target) + "/").allowed)
        refused = reserve(self.kit, two, nested)
        self.assertFalse(refused.allowed)
        self.assertIn("one/same-slug", " ".join(refused.reasons))
        self.assertTrue(reserve(self.kit, two, self.kit / "repo-next").allowed)
        self.assertEqual(state.read_state(one).assignments[0].targets, [str(self.target) + "/"])

    def test_session_claim_holds_admission_lock_through_publication(self):
        one, two = self.task("one"), self.task("two")
        self.assertTrue(reserve(self.kit, one, self.target).allowed)
        self.assertTrue(reserve(self.kit, two, self.kit / "disjoint").allowed)
        native_id = "182689df"

        def claim_other():
            def claim(doc, peers):
                conflict = admission.session_owner_conflict(doc, peers, 1, (native_id,))
                if not conflict:
                    doc.get_assignment(1).native.id = native_id
                return conflict

            with locks.run_guard(two.parent):
                return admission.update_session_claim(two, kit_root=self.kit, mutate=claim)

        # Refuse a contended flock immediately with a deterministic clock.
        real_lock = locks.admission_lock

        def lock_without_wait(root):
            return real_lock(root, timeout=1, monotonic=iter([0, 2]).__next__)

        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            def claim_first(doc, peers):
                blocked = pool.submit(claim_other)
                with self.assertRaises(locks.LockTimeout):
                    blocked.result(timeout=5)
                doc.get_assignment(1).native.id = native_id

            with mock.patch.object(locks, "admission_lock", lock_without_wait), locks.run_guard(one.parent):
                admission.update_session_claim(one, kit_root=self.kit, mutate=claim_first)
            refused = pool.submit(claim_other).result(timeout=5)

        self.assertIn("one/same-slug nn=01", refused)
        self.assertEqual(state.read_state(one).get_assignment(1).native.id, native_id)
        self.assertEqual(state.read_state(two).get_assignment(1).native.id, "")

    def test_unreadable_task_or_manager_failure_prevents_reservation(self):
        one, two = self.task("one"), self.task("two")
        self.assertFalse(reserve(self.kit, one, self.target, None).allowed)
        two.write_text("[broken", encoding="utf-8")
        result = reserve(self.kit, one, self.target)
        self.assertFalse(result.allowed)
        self.assertIn(str(two), " ".join(result.reasons))
        self.assertEqual(state.read_state(one).task.next_nn, 1)

    def test_admission_reports_the_path_and_invalid_targets_field(self):
        current, peer = self.task("one"), self.task("two")
        for malformed in (current, peer):
            with self.subTest(path=malformed):
                valid = malformed.read_text(encoding="utf-8")
                invalid = valid.replace(f'targets = ["{self.target}"]', "targets = [1]")
                self.assertNotEqual(valid, invalid)
                malformed.write_text(invalid, encoding="utf-8")
                try:
                    with mock.patch.object(admission, "add_assignment",
                                           side_effect=AssertionError("unexpected reservation")):
                        result = reserve(self.kit, current, self.target, sessions=None)
                    self.assertFalse(result.allowed)
                    self.assertIn(str(malformed), result.reasons[0])
                    self.assertIn("task.targets", result.reasons[0])
                    self.assertEqual(malformed.read_text(encoding="utf-8"), invalid)
                finally:
                    malformed.write_text(valid, encoding="utf-8")

    def test_invalid_peer_scope_leaves_the_current_document_unchanged(self):
        current, peer = self.task("one"), self.task("two")
        self.assertTrue(reserve(self.kit, peer, self.target).allowed)
        state.update_state(peer, lambda doc: doc.assignments[0].targets.clear())
        before = current.read_bytes()
        result = reserve(self.kit, current, self.kit / "disjoint")
        self.assertFalse(result.allowed)
        self.assertIn(str(peer.relative_to(self.kit)), result.reasons[0])
        self.assertEqual(current.read_bytes(), before)

    def test_writer_reservation_stays_in_force_until_closure(self):
        one, two = self.task("one"), self.task("two")
        self.assertTrue(reserve(self.kit, one, self.target).allowed)
        for status in ("prepared", "launched", "working", "finished", "receipt_received", "receipt_validated"):
            state.update_state(one, lambda doc: state.append_event(doc.assignments[0], status, by="fixture", at=AT))
            with self.subTest(status=status):
                self.assertFalse(reserve(self.kit, two, self.target).allowed)

    def test_native_identity_blocks_after_closure_even_when_cwd_is_disjoint(self):
        one, two = self.task("one"), self.task("two")
        self.assertTrue(reserve(self.kit, one, self.target).allowed)

        def close(doc):
            assignment = doc.assignments[0]
            assignment.native.id = "a1b2c3d4"
            for status in ("prepared", "launched", "working", "finished", "receipt_received", "receipt_validated", "accepted"):
                state.append_event(assignment, status, by="fixture", at=AT)

        state.update_state(one, close)
        manager = {"id": "a1b2c3d4", "name": "renamed", "cwd": str(self.kit / "unrelated"), "state": "working",
                   "status": "waiting", "waitingFor": "permission prompt"}
        result = reserve(self.kit, two, self.target, [manager])
        self.assertFalse(result.allowed)
        self.assertIn("waiting_approval", result.reasons[0])
