"""Tests for shared snapshot formatting and access to run files."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from scripts import task_paths
from scripts.marina import envelope, run_files
from scripts.state import Assignment
from scripts.state.model import NativeMeta


class SnapshotTests(unittest.TestCase):
    def test_snapshot_uses_envelope_target_order_or_node_targets(self):
        a = Assignment(
            nn=12, role="node-backend", type="implementação", mode="writer", edge="inicia",
            predecessor=0, targets=["/target-a"], title="t1 — node-backend — 12 — implementação",
            state="finished", handoff="12-node-backend-handoff.md", receipt="12-node-backend-receipt.md",
            git_before="", allowlist=[], native=NativeMeta("claude", id="abcd1234"), events=[],
        )
        env = envelope.parse_envelope({
            "targets": ["/target-b", "/target-a"],
            "branches": {"/target-a": "topic", "/target-b": "topic"},
            "allowlist": [], "review": "each_stage", "max_corrections": 0, "max_duration": "1h",
            "judge_max_calls": 0, "on_pass_with_risks": "stop",
            "stages": [{"role": a.role, "handoff": "stage-handoff.md", "targets": a.targets}],
        })

        def snapshot(target: str) -> str:
            return f"{target}\n"

        self.assertEqual(run_files.git_after_text(a, env, snapshot), "/target-b\n/target-a\n")
        self.assertEqual(run_files.git_after_text(a, None, snapshot), "/target-a\n")

    def test_git_after_path_uses_at_least_two_digits(self):
        task_dir = Path("/kit/task")
        self.assertEqual(run_files.git_after_path(task_dir, 2), task_dir / "git-after-02.txt")
        self.assertEqual(run_files.git_after_path(task_dir, 102), task_dir / "git-after-102.txt")

    def test_task_file_rejects_symlinked_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            task_dir = Path(tmp) / "task"
            task_dir.mkdir()
            target = Path(tmp) / "other.txt"
            target.write_text("other task\n", encoding="utf-8")
            path = run_files.git_after_path(task_dir, 1)
            path.symlink_to(target)
            with self.assertRaises(task_paths.TaskPathError):
                run_files.task_file(task_dir, path.name)
            self.assertEqual(target.read_text(encoding="utf-8"), "other task\n")
