"""Tests for scripts/status_claude.py — observes working/waiting_approval/
finished per G2, filtering by the confirmed `cwd` field and/or title
prefix. Every manager call is injected; never the real installed CLI.
"""

from __future__ import annotations

import contextlib
import datetime
import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from scripts import state as st
from scripts import status_claude

AT = datetime.datetime(2026, 1, 1, 10, 0, 0, tzinfo=datetime.timezone.utc)


def _write_scratch_state(path, *, assignment_state: str, at: datetime.datetime = AT) -> None:
    """Build a minimal one-assignment `state.toml` at `path`, with that
    assignment already in `assignment_state` (jumping there directly via
    `append_event(..., enforce=False)` — a legitimate test-fixture use of
    that escape hatch, never used by production code). Never touches real
    `.agent-state/` content."""

    task = st.Task(
        project="demo-project",
        slug="demo-task",
        title="Demo task",
        phase="delivery",
        kit_root="/tmp/kit",
        targets=["/tmp/kit"],
        journal=str(Path(path).parent / "checkpoint.md"),
        next_nn=1,
        created_at=at,
        updated_at=at,
    )
    doc = st.StateDoc(schema=1, task=task, assignments=[])
    assignment = st.add_assignment(
        doc, role="node-backend", type_="implementação", edge="inicia", predecessor=0,
        targets=["/tmp/kit"], at=at,
    )
    if assignment_state != "reserved":
        st.append_event(assignment, assignment_state, by="test-fixture", at=at, enforce=False)
    st.write_state(path, doc)


def _session(**overrides) -> dict:
    base = {"name": "demo-task — node-backend — 01 — implementação", "cwd": "/mnt/kit", "state": "working"}
    base.update(overrides)
    return base


class ClassifySessionTests(unittest.TestCase):
    """Acceptance criterion 8: one fixture example of each classification."""

    def test_working(self):
        self.assertEqual(status_claude.classify_session(_session(state="working")), "working")

    def test_waiting_approval_with_permission_prompt(self):
        session = _session(state="working", status="waiting", waitingFor="permission prompt")
        self.assertEqual(status_claude.classify_session(session), "waiting_approval")

    def test_finished_done(self):
        self.assertEqual(status_claude.classify_session(_session(state="done")), "finished")

    def test_blocked_idle_without_waiting_for_is_finished(self):
        # dontAsk background sessions end their turn in this state after denials (F1, Q2).
        session = _session(state="blocked", status="idle", waitingFor=None)
        self.assertEqual(status_claude.classify_session(session), "finished")

    def test_blocked_idle_missing_waiting_for_key_is_finished(self):
        self.assertEqual(status_claude.classify_session(_session(state="blocked", status="idle")), "finished")

    def test_working_idle_without_waiting_for_is_finished(self):
        # CLI 2.1.306 left a --bg session that had ended its turn in this state for
        # minutes (F6 acceptance, session d52d4a87); without this the run waited forever.
        self.assertEqual(
            status_claude.classify_session(_session(state="working", status="idle", waitingFor=None)), "finished"
        )
        self.assertEqual(status_claude.classify_session(_session(state="working", status="idle")), "finished")

    def test_working_busy_and_working_without_status_stay_working(self):
        self.assertEqual(status_claude.classify_session(_session(state="working", status="busy")), "working")
        self.assertEqual(status_claude.classify_session(_session(state="working")), "working")

    def test_blocked_busy_stays_unknown(self):
        self.assertEqual(status_claude.classify_session(_session(state="blocked", status="busy")), "unknown")

    def test_finished_stopped(self):
        self.assertEqual(status_claude.classify_session(_session(state="stopped")), "finished")

    def test_finished_failed(self):
        self.assertEqual(status_claude.classify_session(_session(state="failed")), "finished")

    def test_interactive_session_missing_state_is_unknown_not_an_error(self):
        self.assertEqual(status_claude.classify_session({"name": "interactive"}), "unknown")

    def test_unknown_manager_state_still_fails_loudly(self):
        with self.assertRaises(status_claude.common.ManagerSchemaError):
            status_claude.classify_session(_session(state="sleeping"))


class FindTaskSessionsTests(unittest.TestCase):
    def test_matches_by_cwd(self):
        sessions = [_session(cwd="/mnt/kit"), _session(name="other — x — 01 — implementação", cwd="/mnt/other")]
        hits = status_claude.find_task_sessions(sessions, cwd="/mnt/kit")
        self.assertEqual(len(hits), 1)

    def test_matches_by_title_prefix(self):
        sessions = [_session(), _session(name="other-task — x — 01 — implementação", cwd="/mnt/other")]
        hits = status_claude.find_task_sessions(sessions, title_prefix="demo-task —")
        self.assertEqual(len(hits), 1)

    def test_neither_filter_matches_nothing(self):
        sessions = [_session()]
        self.assertEqual(status_claude.find_task_sessions(sessions), [])

    def test_both_filters_supplied_require_both_to_match(self):
        # Same cwd, different task title: cwd alone would (wrongly) match.
        same_cwd_other_task = _session(name="other-task — x — 01 — implementação", cwd="/mnt/kit")
        sessions = [_session(cwd="/mnt/kit"), same_cwd_other_task]
        hits = status_claude.find_task_sessions(sessions, cwd="/mnt/kit", title_prefix="demo-task —")
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["name"], "demo-task — node-backend — 01 — implementação")


class SessionNnTests(unittest.TestCase):
    """`session_nn` parses the `nn` segment of the "<task> — <role> —
    <nn> — <type>" title convention (docs/agent-workflow.md)."""

    def test_parses_nn_from_a_well_formed_title(self):
        self.assertEqual(
            status_claude.session_nn("gate-launch-scripts — kit-tooling — 03 — correção"), 3
        )

    def test_none_for_a_title_without_four_segments(self):
        self.assertIsNone(status_claude.session_nn("interactive"))

    def test_none_when_the_nn_segment_is_not_numeric(self):
        self.assertIsNone(status_claude.session_nn("a — b — not-a-number — c"))


class FindTaskSessionsDisambiguationTests(unittest.TestCase):
    """Finding 1 (`02-reviewer-receipt.md`): `--id`/`--nn` narrow a
    `cwd`/`title_prefix` match down to one specific assignment, for
    `watch_claude.run_watch` to consume (see `test_watch_claude.py`'s
    `RunWatchAmbiguityTests` for the loud-error side of this fix)."""

    def _same_task_two_assignments(self):
        return [
            _session(name="gate-launch-scripts — kit-tooling — 01 — implementação", cwd="/mnt/kit", state="done", id="aaaaaaaa"),
            _session(name="gate-launch-scripts — reviewer — 02 — revisão", cwd="/mnt/kit", state="working", id="bbbbbbbb"),
        ]

    def test_cwd_and_title_prefix_alone_still_match_both(self):
        hits = status_claude.find_task_sessions(
            self._same_task_two_assignments(), cwd="/mnt/kit", title_prefix="gate-launch-scripts —"
        )
        self.assertEqual(len(hits), 2)

    def test_native_id_narrows_to_exactly_one(self):
        hits = status_claude.find_task_sessions(
            self._same_task_two_assignments(),
            cwd="/mnt/kit",
            title_prefix="gate-launch-scripts —",
            native_id="bbbbbbbb",
        )
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["id"], "bbbbbbbb")

    def test_nn_narrows_to_exactly_one(self):
        hits = status_claude.find_task_sessions(
            self._same_task_two_assignments(),
            cwd="/mnt/kit",
            title_prefix="gate-launch-scripts —",
            nn=2,
        )
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["id"], "bbbbbbbb")

    def test_nn_or_native_id_alone_is_a_sufficient_filter(self):
        hits = status_claude.find_task_sessions(self._same_task_two_assignments(), nn=1)
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["id"], "aaaaaaaa")


class ReportTests(unittest.TestCase):
    def test_waiting_approval_prints_literal_attach_instruction(self):
        session = _session(id="182689df", status="waiting", waitingFor="permission prompt")
        lines = status_claude.report([session])
        self.assertEqual(lines[0].attach_message, "claude attach 182689df")

    def test_non_waiting_session_has_no_attach_message(self):
        lines = status_claude.report([_session()])
        self.assertIsNone(lines[0].attach_message)


class MainCliTests(unittest.TestCase):
    def _run_main_with(self, sessions: list[dict], argv: list[str]):
        import scripts.common as common

        original = common.list_manager_sessions
        common.list_manager_sessions = lambda **kwargs: sessions
        try:
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = status_claude.main(argv)
            return rc, buf.getvalue()
        finally:
            common.list_manager_sessions = original

    def test_waiting_approval_session_exits_nonzero_and_prints_attach(self):
        session = _session(id="182689df", status="waiting", waitingFor="permission prompt")
        rc, out = self._run_main_with([session], ["--cwd", "/mnt/kit"])
        self.assertEqual(rc, 1)
        self.assertIn("claude attach 182689df", out)

    def test_finished_session_exits_zero(self):
        rc, out = self._run_main_with([_session(state="done")], ["--cwd", "/mnt/kit"])
        self.assertEqual(rc, 0)
        self.assertIn("finished", out)

    def test_missing_filter_arguments_rejected(self):
        buf = io.StringIO()
        with redirect_stdout(io.StringIO()):
            import contextlib

            with contextlib.redirect_stderr(buf):
                rc = status_claude.main([])
        self.assertEqual(rc, 2)
        self.assertIn("--cwd/--title-prefix", buf.getvalue())

    def test_id_alone_satisfies_the_required_filter_check(self):
        session = _session(id="bbbbbbbb", state="working")
        rc, out = self._run_main_with([session], ["--id", "bbbbbbbb"])
        self.assertEqual(rc, 0)
        self.assertIn("working", out)


class RecordObservedTransitionTests(unittest.TestCase):
    """Finding 2 (tooling-gaps-fix): `record_observed_transition` persists
    one observed G2 transition into a `state.toml`, reusing
    `scripts.state.append_event`/`can_transition` for legality — never
    reimplementing it. Uses a scratch, temp-dir `state.toml` only; never
    real `.agent-state/` content."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.state_path = Path(self.tmpdir.name) / "state.toml"

    def test_records_legal_transition_and_updates_last_seen(self):
        _write_scratch_state(self.state_path, assignment_state="launched")
        wrote = status_claude.record_observed_transition(self.state_path, 1, "working", at=AT)
        self.assertTrue(wrote)

        doc = st.read_state(self.state_path)
        a = doc.get_assignment(1)
        self.assertEqual(a.state, "working")
        self.assertEqual(a.events[-1].to, "working")
        self.assertEqual(a.events[-1].from_, "launched")
        self.assertEqual(a.events[-1].by, "status")
        self.assertEqual(a.native.last_seen, "working")
        self.assertEqual(a.native.last_seen_at, AT)

    def test_idle_right_after_launch_waits_for_the_grace(self):
        # F6 acceptance A3: idle 0.3 s after launch is not an end of turn yet.
        _write_scratch_state(self.state_path, assignment_state="launched")
        idle = _session(state="working", status="idle")
        early = AT + datetime.timedelta(seconds=1)
        self.assertFalse(status_claude.record_observed_transition(self.state_path, 1, "finished", at=early, session=idle))
        self.assertEqual(st.read_state(self.state_path).get_assignment(1).state, "launched")
        late = AT + status_claude.LAUNCH_IDLE_GRACE
        self.assertTrue(status_claude.record_observed_transition(self.state_path, 1, "finished", at=late, session=idle))
        self.assertEqual(st.read_state(self.state_path).get_assignment(1).state, "finished")

    def test_terminal_manager_state_right_after_launch_is_finished(self):
        _write_scratch_state(self.state_path, assignment_state="launched")
        early = AT + datetime.timedelta(seconds=1)
        wrote = status_claude.record_observed_transition(
            self.state_path, 1, "finished", at=early, session=_session(state="done")
        )
        self.assertTrue(wrote)

    def test_idle_after_working_is_finished_without_grace(self):
        _write_scratch_state(self.state_path, assignment_state="working")
        early = AT + datetime.timedelta(seconds=1)
        wrote = status_claude.record_observed_transition(
            self.state_path, 1, "finished", at=early, session=_session(state="blocked", status="idle")
        )
        self.assertTrue(wrote)

    def test_waiting_approval_and_finished_are_also_recordable(self):
        _write_scratch_state(self.state_path, assignment_state="working")
        wrote = status_claude.record_observed_transition(self.state_path, 1, "waiting_approval", at=AT)
        self.assertTrue(wrote)
        self.assertEqual(st.read_state(self.state_path).get_assignment(1).state, "waiting_approval")

    def test_absent_and_unknown_do_not_open_state_or_lock(self):
        for classification in (None, "unknown"):
            with self.subTest(classification=classification):
                self.assertFalse(status_claude.record_observed_transition(self.state_path, 1, classification))
                self.assertEqual(list(self.state_path.parent.iterdir()), [])

    def test_managed_writer_requires_snapshot_before_finished(self):
        task_dir = self.state_path.parent / ".agent-state" / "demo-project" / "tasks" / "demo-task"
        task_dir.mkdir(parents=True)
        path = task_dir / "state.toml"
        _write_scratch_state(path, assignment_state="working")
        doc = st.read_state(path)
        doc.get_assignment(1).native.id = "182689df"
        st.write_state(path, doc)
        terminal = _session(state="done", id="182689df")
        capture = mock.Mock(return_value="complete snapshot\n")

        with mock.patch.object(status_claude, "atomic_write_text", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(OSError, "disk full"):
                status_claude.record_observed_transition(path, 1, None, at=AT, session=terminal, git_snapshot=capture)
        self.assertEqual(st.read_state(path).get_assignment(1).state, "working")
        self.assertFalse((task_dir / "git-after-01.txt").exists())

        self.assertTrue(status_claude.record_observed_transition(path, 1, None, at=AT, session=terminal,
                                                                git_snapshot=capture))
        self.assertEqual(st.read_state(path).get_assignment(1).state, "finished")
        self.assertEqual((task_dir / "git-after-01.txt").read_text(encoding="utf-8"), "complete snapshot\n")

    def test_no_write_when_classification_is_unknown(self):
        _write_scratch_state(self.state_path, assignment_state="launched")
        before = self.state_path.read_text(encoding="utf-8")
        wrote = status_claude.record_observed_transition(self.state_path, 1, "unknown", at=AT)
        self.assertFalse(wrote)
        self.assertEqual(self.state_path.read_text(encoding="utf-8"), before)

    def test_no_write_when_classification_is_none_no_session_matched(self):
        _write_scratch_state(self.state_path, assignment_state="launched")
        before = self.state_path.read_text(encoding="utf-8")
        wrote = status_claude.record_observed_transition(self.state_path, 1, None, at=AT)
        self.assertFalse(wrote)
        self.assertEqual(self.state_path.read_text(encoding="utf-8"), before)

    def test_no_op_no_duplicate_event_when_already_in_target_state(self):
        _write_scratch_state(self.state_path, assignment_state="working")
        before = self.state_path.read_text(encoding="utf-8")
        wrote = status_claude.record_observed_transition(self.state_path, 1, "working", at=AT)
        self.assertFalse(wrote)
        self.assertEqual(self.state_path.read_text(encoding="utf-8"), before)

    def test_illegal_transition_warns_to_stderr_and_skips_write_rather_than_raising(self):
        # `prepared` can only legally go to `launched`/`uncertain` (G2); an
        # observed "working" here would be illegal — the defensive guard
        # for launch-claude never having actually run.
        _write_scratch_state(self.state_path, assignment_state="prepared")
        before = self.state_path.read_text(encoding="utf-8")
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            wrote = status_claude.record_observed_transition(self.state_path, 1, "working", at=AT)
        self.assertFalse(wrote)
        self.assertIn("illegal", buf.getvalue())
        self.assertEqual(self.state_path.read_text(encoding="utf-8"), before)


GRACE_OFFSETS = {0: None, 59: None, 60: "finished", 61: "finished"}
IDLE_SESSIONS = {
    "working/idle": {"state": "working", "status": "idle"},
    "blocked/idle": {"state": "blocked", "status": "idle"},
}


def _assignment(state: str, *, launched_at: datetime.datetime | None = AT) -> st.Assignment:
    """An in-memory assignment in `state`; `launched_at=None` omits the `launched` event."""

    doc = st.StateDoc(schema=1, task=st.Task(
        project="demo-project", slug="demo-task", title="Demo task", phase="delivery", kit_root="/tmp/kit",
        targets=["/tmp/kit"], journal="/tmp/kit/checkpoint.md", next_nn=1, created_at=AT, updated_at=AT,
    ), assignments=[])
    a = st.add_assignment(doc, role="node-backend", type_="implementação", edge="inicia", predecessor=0,
                          targets=["/tmp/kit"], at=AT)
    if launched_at is not None:
        st.append_event(a, "launched", by="test-fixture", at=launched_at, enforce=False)
    if state != a.state:
        st.append_event(a, state, by="test-fixture", at=AT, enforce=False)
    if launched_at is None:
        a.events = [e for e in a.events if e.to != "launched"]
    return a


class ObservedStateTests(unittest.TestCase):
    """Stage 2: `observed_state` is the one pure rule every persisting caller uses."""

    def test_idle_on_a_launched_node_waits_for_the_grace(self):
        for label, idle in IDLE_SESSIONS.items():
            for offset, expected in GRACE_OFFSETS.items():
                with self.subTest(session=label, offset=offset):
                    at = AT + datetime.timedelta(seconds=offset)
                    self.assertEqual(status_claude.observed_state(_assignment("launched"), _session(**idle), at=at),
                                     expected)

    def test_native_terminal_state_is_finished_at_once(self):
        for native in ("done", "failed", "stopped"):
            with self.subTest(native=native):
                self.assertEqual(status_claude.observed_state(_assignment("launched"), _session(state=native), at=AT),
                                 "finished")

    def test_idle_on_a_node_already_working_is_finished_at_once(self):
        for label, idle in IDLE_SESSIONS.items():
            with self.subTest(session=label):
                self.assertEqual(status_claude.observed_state(_assignment("working"), _session(**idle), at=AT),
                                 "finished")

    def test_omitted_session_keeps_the_legacy_classification_but_not_past_the_grace(self):
        a = _assignment("launched")
        self.assertEqual(status_claude.observed_state(a, None, at=AT, classification="working"), "working")
        self.assertIsNone(status_claude.observed_state(a, None, at=AT + datetime.timedelta(seconds=59),
                                                       classification="finished"))
        self.assertEqual(status_claude.observed_state(a, None, at=AT + datetime.timedelta(seconds=60),
                                                      classification="finished"), "finished")
        self.assertIsNone(status_claude.observed_state(a, None, at=AT))

    def test_the_session_outranks_a_supplied_classification(self):
        idle = _session(state="working", status="idle")
        self.assertIsNone(status_claude.observed_state(_assignment("launched"), idle, at=AT, classification="finished"))
        busy = _session(state="working", status="busy")
        self.assertEqual(status_claude.observed_state(_assignment("launched"), busy, at=AT, classification="finished"),
                         "working")

    def test_without_a_reliable_launch_timestamp_idle_is_not_evidence(self):
        idle = _session(state="blocked", status="idle")
        late = AT + datetime.timedelta(hours=1)
        self.assertIsNone(status_claude.observed_state(_assignment("launched", launched_at=None), idle, at=late))
        naive = AT.replace(tzinfo=None)
        self.assertIsNone(status_claude.observed_state(_assignment("launched", launched_at=naive), idle, at=late))
        self.assertIsNone(status_claude.observed_state(_assignment("launched"), idle, at=late.replace(tzinfo=None)))
        # A native terminal state needs no timestamp.
        done = _session(state="done")
        self.assertEqual(status_claude.observed_state(_assignment("launched", launched_at=None), done, at=late),
                         "finished")

    def test_unknown_waiting_and_working_sessions(self):
        a = _assignment("launched")
        self.assertIsNone(status_claude.observed_state(a, {"name": "interactive"}, at=AT))
        waiting = _session(state="working", status="waiting", waitingFor="permission prompt")
        self.assertEqual(status_claude.observed_state(a, waiting, at=AT), "waiting_approval")
        self.assertEqual(status_claude.observed_state(a, _session(state="working", status="busy"), at=AT), "working")


class RecordObservedTransitionLegacyTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.state_path = Path(self.tmpdir.name) / "state.toml"

    def test_finished_without_a_session_does_not_bypass_the_grace(self):
        _write_scratch_state(self.state_path, assignment_state="launched")
        before = self.state_path.read_text(encoding="utf-8")
        early = AT + datetime.timedelta(seconds=1)
        self.assertFalse(status_claude.record_observed_transition(self.state_path, 1, "finished", at=early))
        self.assertEqual(self.state_path.read_text(encoding="utf-8"), before)
        late = AT + status_claude.LAUNCH_IDLE_GRACE
        self.assertTrue(status_claude.record_observed_transition(self.state_path, 1, "finished", at=late))


class MainCliStateRecordingTests(unittest.TestCase):
    """Finding 2 through the real CLI `main()` entry point: `--state`/`--nn`
    required together, and `status-claude`'s existing human-read behavior
    stays unchanged when neither is supplied."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.state_path = Path(self.tmpdir.name) / "state.toml"

    def _run_main_with(self, sessions: list[dict], argv: list[str]):
        import scripts.common as common

        original = common.list_manager_sessions
        common.list_manager_sessions = lambda **kwargs: sessions
        try:
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), contextlib.redirect_stderr(err):
                rc = status_claude.main(argv)
            return rc, out.getvalue(), err.getvalue()
        finally:
            common.list_manager_sessions = original

    def test_state_without_nn_is_rejected(self):
        rc, out, err = self._run_main_with([], ["--cwd", "/mnt/kit", "--state", str(self.state_path)])
        self.assertEqual(rc, 2)
        self.assertIn("--state requires --nn", err)

    def test_nn_without_state_is_allowed_as_a_pure_filter(self):
        """RISK 2 (tooling-gaps-fix): --nn alone must keep working as a pure
        disambiguation filter, with no persistence attempted — a capability
        already reviewed and endorsed in a prior task (gate-launch-scripts)."""
        session = _session(state="working", cwd="/mnt/kit", name="demo-task — node-backend — 01 — implementação")
        with mock.patch.object(st, "read_state", side_effect=AssertionError("unexpected state read")):
            rc, out, err = self._run_main_with([session], ["--nn", "1"])
        self.assertEqual(rc, 0)
        self.assertIn("working", out)
        self.assertEqual(err, "")

    def test_state_and_nn_together_persist_the_observed_transition(self):
        _write_scratch_state(self.state_path, assignment_state="launched")
        session = _session(state="working", cwd="/mnt/kit", name="demo-task — node-backend — 01 — implementação")
        rc, out, err = self._run_main_with(
            [session], ["--cwd", "/mnt/kit", "--nn", "1", "--state", str(self.state_path)]
        )
        self.assertEqual(rc, 0, err)
        self.assertEqual(st.read_state(self.state_path).get_assignment(1).state, "working")

    def test_manager_response_cannot_overwrite_a_newer_waiting_approval(self):
        _write_scratch_state(self.state_path, assignment_state="working")
        session = _session(id="abc123", status="busy")
        argv = ["--nn", "1", "--state", str(self.state_path)]
        doc = st.read_state(self.state_path)
        doc.get_assignment(1).native.id = session["id"]
        st.write_state(self.state_path, doc)

        def manager():
            def wait_for_approval(fresh):
                assignment = fresh.get_assignment(1)
                st.append_event(assignment, "waiting_approval", by="concurrent", at=AT)
            st.update_state(self.state_path, wait_for_approval)
            return [session]

        with mock.patch.object(status_claude.common, "list_manager_sessions", manager):
            with redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(status_claude.main(argv), 0)
        assignment = st.read_state(self.state_path).get_assignment(1)
        self.assertEqual(assignment.state, "waiting_approval")
        self.assertEqual(assignment.events[-1].by, "concurrent")

        rc, _, err = self._run_main_with([session], argv)
        self.assertEqual(rc, 0, err)
        assignment = st.read_state(self.state_path).get_assignment(1)
        self.assertEqual(assignment.state, "working")
        self.assertEqual([event.by for event in assignment.events[-2:]], ["concurrent", "status"])

    def test_manager_observation_survives_an_update_to_a_different_assignment(self):
        _write_scratch_state(self.state_path, assignment_state="launched")
        argv = ["--nn", "1", "--state", str(self.state_path)]
        at = AT + datetime.timedelta(seconds=1)

        def manager():
            def add_review(fresh):
                st.add_assignment(
                    fresh, role="reviewer", type_="revisão", edge="revisa",
                    predecessor=1, targets=["/tmp/kit"], at=AT,
                )
            st.update_state(self.state_path, add_review)
            return [_session()]

        with mock.patch.object(status_claude.common, "list_manager_sessions", manager):
            with mock.patch.object(status_claude, "_now", return_value=at):
                with redirect_stdout(io.StringIO()):
                    self.assertEqual(status_claude.main(argv), 0)
        doc = st.read_state(self.state_path)
        self.assertEqual(doc.get_assignment(1).state, "working")
        self.assertEqual(doc.get_assignment(1).events[-1].at, at)
        self.assertEqual(doc.get_assignment(2).state, "reserved")

    def test_idle_on_a_launched_node_waits_for_the_grace(self):
        """Stage 2 parity: the CLI persists through the same rule as runner/accept/watch."""

        name = "demo-task — node-backend — 01 — implementação"
        for label, idle in IDLE_SESSIONS.items():
            for offset, expected in GRACE_OFFSETS.items():
                with self.subTest(session=label, offset=offset):
                    _write_scratch_state(self.state_path, assignment_state="launched")
                    at = AT + datetime.timedelta(seconds=offset)
                    with mock.patch.object(status_claude, "_now", lambda: at, create=True):
                        rc, out, err = self._run_main_with(
                            [_session(name=name, **idle)], ["--nn", "1", "--state", str(self.state_path)]
                        )
                    self.assertEqual(rc, 0, err)
                    # The listing stays the raw manager reading.
                    self.assertIn("finished", out)
                    a = st.read_state(self.state_path).get_assignment(1)
                    self.assertEqual(a.state, expected or "launched")
                    if expected:
                        self.assertEqual(a.events[-1].at, at)

    def test_native_terminal_state_is_recorded_at_once(self):
        _write_scratch_state(self.state_path, assignment_state="launched")
        with mock.patch.object(status_claude, "_now", lambda: AT, create=True):
            rc, _, err = self._run_main_with([_session(state="failed")], ["--nn", "1", "--state", str(self.state_path)])
        self.assertEqual(rc, 0, err)
        self.assertEqual(st.read_state(self.state_path).get_assignment(1).state, "finished")

    def test_without_state_or_nn_behaves_exactly_as_before(self):
        """Regression: `report()`/`main()`'s existing multi-match, human-read
        output is unaffected when `--state`/`--nn` are not supplied — purely
        additive."""

        session = _session(state="done", cwd="/mnt/kit")
        rc, out, err = self._run_main_with([session], ["--cwd", "/mnt/kit"])
        self.assertEqual(rc, 0)
        self.assertIn("finished", out)
        self.assertEqual(err, "")

    def test_symlinked_state_is_refused_before_the_manager_or_any_write(self):
        """Plan stage 3: `--state` gets the same confinement as `scripts.state`."""

        outside = Path(self.tmpdir.name) / "outside.toml"
        _write_scratch_state(outside, assignment_state="launched")
        before = outside.read_bytes()
        link = Path(self.tmpdir.name) / "linked-state.toml"
        link.symlink_to(outside)
        with mock.patch.object(status_claude, "record_observed_transition") as recorder:
            rc, _, err = self._run_main_with([_session(state="failed")], ["--nn", "1", "--state", str(link)])
        self.assertEqual(rc, 2)
        self.assertIn("symlink", err)
        recorder.assert_not_called()
        self.assertEqual(outside.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
