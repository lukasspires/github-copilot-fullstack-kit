"""Tests for scripts/task_paths.py — canonical task directory and confinement.

Every fixture lives in a temporary directory; symlinks point at a sibling
`outside/` directory of the same temporary tree, whose contents are compared
before and after to prove nothing is written there. Never touches the real
`.agent-state/`.
"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from scripts import task_paths
from scripts.task_paths import TaskPathError


def snapshot(root: Path) -> dict[str, bytes | None]:
    out: dict[str, bytes | None] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        for name in dirnames + filenames:
            path = Path(dirpath) / name
            out[str(path.relative_to(root))] = None if path.is_dir() else path.read_bytes()
    return out


class TaskPathsFixture:
    def __init__(self, tmp: str, *, kit_name: str = "kit"):
        self.tmp = Path(tmp)
        self.kit = self.tmp / kit_name
        self.outside = self.tmp / "outside"
        self.outside.mkdir()
        (self.outside / "tasks" / "t1").mkdir(parents=True)
        (self.outside / "victim.toml").write_text("victim\n", encoding="utf-8")
        self.task_dir = self.kit / ".agent-state" / "demo" / "tasks" / "t1"

    def make_task(self) -> Path:
        self.task_dir.mkdir(parents=True)
        return self.task_dir


class SlugAndLayoutTest(unittest.TestCase):
    def test_task_directory_is_canonical_and_need_not_exist(self):
        with tempfile.TemporaryDirectory() as tmp:
            fx = TaskPathsFixture(tmp)
            self.assertEqual(task_paths.task_directory(fx.kit, "demo", "t1"), fx.task_dir)
            self.assertEqual(task_paths.task_state_path(fx.kit, "demo", "t1"), fx.task_dir / "state.toml")

    def test_bad_slugs_are_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            fx = TaskPathsFixture(tmp)
            for project, task in (("Demo", "t1"), ("demo", "../t1"), ("demo", "t 1"), ("", "t1"), ("demo", ".")):
                with self.subTest(project=project, task=task), self.assertRaises(TaskPathError):
                    task_paths.task_directory(fx.kit, project, task)

    def test_error_is_a_value_error(self):
        self.assertTrue(issubclass(TaskPathError, ValueError))

    def test_spaces_and_accents_in_the_kit_root_are_legitimate(self):
        with tempfile.TemporaryDirectory() as tmp:
            fx = TaskPathsFixture(tmp, kit_name="meu kit — ação")
            fx.make_task()
            (fx.task_dir / "state.toml").write_text("x", encoding="utf-8")
            self.assertEqual(task_paths.task_state_path(fx.kit, "demo", "t1"), fx.task_dir / "state.toml")
            self.assertEqual(task_paths.task_dir_for_state(fx.task_dir / "state.toml", kit_root=fx.kit), fx.task_dir)
            self.assertEqual(task_paths.validate_explicit_state(fx.task_dir / "state.toml"),
                             fx.task_dir / "state.toml")


class SymlinkTest(unittest.TestCase):
    """A symlink at any level below the kit root is refused, broken or not."""

    def _assert_refused(self, fx: TaskPathsFixture) -> None:
        before = snapshot(fx.outside)
        with self.assertRaises(TaskPathError):
            task_paths.task_state_path(fx.kit, "demo", "t1")
        with self.assertRaises(TaskPathError):
            task_paths.task_dir_for_state(fx.task_dir / "state.toml", kit_root=fx.kit)
        with self.assertRaises(TaskPathError):
            task_paths.validate_explicit_state(fx.task_dir / "state.toml")
        self.assertEqual(snapshot(fx.outside), before)

    def test_symlinked_agent_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            fx = TaskPathsFixture(tmp)
            fx.kit.mkdir()
            (fx.outside / "demo" / "tasks" / "t1").mkdir(parents=True)
            (fx.kit / ".agent-state").symlink_to(fx.outside)
            self._assert_refused(fx)

    def test_symlinked_project(self):
        with tempfile.TemporaryDirectory() as tmp:
            fx = TaskPathsFixture(tmp)
            (fx.kit / ".agent-state").mkdir(parents=True)
            (fx.kit / ".agent-state" / "demo").symlink_to(fx.outside)
            self._assert_refused(fx)

    def test_symlinked_tasks(self):
        with tempfile.TemporaryDirectory() as tmp:
            fx = TaskPathsFixture(tmp)
            (fx.kit / ".agent-state" / "demo").mkdir(parents=True)
            (fx.kit / ".agent-state" / "demo" / "tasks").symlink_to(fx.outside / "tasks")
            self._assert_refused(fx)

    def test_symlinked_task(self):
        with tempfile.TemporaryDirectory() as tmp:
            fx = TaskPathsFixture(tmp)
            fx.task_dir.parent.mkdir(parents=True)
            fx.task_dir.symlink_to(fx.outside / "tasks" / "t1")
            self._assert_refused(fx)

    def test_symlinked_state_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            fx = TaskPathsFixture(tmp)
            fx.make_task()
            (fx.task_dir / "state.toml").symlink_to(fx.outside / "victim.toml")
            self._assert_refused(fx)

    def test_broken_symlinks(self):
        for level in ("project", "task", "state"):
            with self.subTest(level=level), tempfile.TemporaryDirectory() as tmp:
                fx = TaskPathsFixture(tmp)
                missing = fx.outside / "missing"
                if level == "project":
                    (fx.kit / ".agent-state").mkdir(parents=True)
                    (fx.kit / ".agent-state" / "demo").symlink_to(missing)
                elif level == "task":
                    fx.task_dir.parent.mkdir(parents=True)
                    fx.task_dir.symlink_to(missing)
                else:
                    fx.make_task()
                    (fx.task_dir / "state.toml").symlink_to(missing)
                self._assert_refused(fx)
                self.assertFalse(missing.exists())

    def test_symlink_resolving_inside_the_task_is_still_an_alias(self):
        with tempfile.TemporaryDirectory() as tmp:
            fx = TaskPathsFixture(tmp)
            fx.make_task()
            (fx.task_dir / "real.toml").write_text("x", encoding="utf-8")
            (fx.task_dir / "state.toml").symlink_to(fx.task_dir / "real.toml")
            with self.assertRaises(TaskPathError):
                task_paths.task_state_path(fx.kit, "demo", "t1")

    def test_symlinked_kit_root_itself_is_the_explicit_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            fx = TaskPathsFixture(tmp)
            fx.make_task()
            (fx.task_dir / "state.toml").write_text("x", encoding="utf-8")
            alias = fx.tmp / "kit-alias"
            alias.symlink_to(fx.kit)
            alias_task = alias / ".agent-state" / "demo" / "tasks" / "t1"
            self.assertEqual(task_paths.task_state_path(alias, "demo", "t1"), alias_task / "state.toml")
            self.assertEqual(task_paths.task_dir_for_state(alias_task / "state.toml", kit_root=alias), alias_task)
            # The state spelled through the resolved root is also canonical for the aliased root.
            self.assertEqual(task_paths.task_dir_for_state(fx.task_dir / "state.toml", kit_root=alias), fx.task_dir)


class TaskFileTest(unittest.TestCase):
    def test_missing_output_file_is_validated_before_creation(self):
        with tempfile.TemporaryDirectory() as tmp:
            fx = TaskPathsFixture(tmp)
            task_dir = fx.make_task()
            target = task_dir / "git-before-01.txt"
            self.assertEqual(task_paths.validate_task_file(target, task_dir=task_dir), target)
            self.assertFalse(target.exists())

    def test_files_outside_or_nested_or_aliased_are_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            fx = TaskPathsFixture(tmp)
            task_dir = fx.make_task()
            (task_dir / "inputs").mkdir()
            (task_dir / "dir.md").mkdir()
            (task_dir / "link.md").symlink_to(fx.outside / "victim.toml")
            for path in (fx.outside / "victim.toml", task_dir / "inputs" / "a.md", task_dir / ".." / "t1" / "a.md",
                         task_dir / "link.md", task_dir / "dir.md", task_dir, task_dir / ".."):
                with self.subTest(path=str(path)), self.assertRaises(TaskPathError):
                    task_paths.validate_task_file(path, task_dir=task_dir)

    def test_state_path_spellings_other_than_canonical_are_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            fx = TaskPathsFixture(tmp)
            task_dir = fx.make_task()
            (task_dir / "state.toml").write_text("x", encoding="utf-8")
            for path in (fx.kit / "elsewhere" / "state.toml", task_dir / "other.toml",
                         fx.kit / ".agent-state" / "demo" / "tasks" / "t1" / ".." / "t1" / "state.toml",
                         fx.kit / ".agent-state" / "demo" / "t1" / "state.toml"):
                with self.subTest(path=str(path)), self.assertRaises(TaskPathError):
                    task_paths.task_dir_for_state(path, kit_root=fx.kit)

    def test_identity_must_match_the_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            fx = TaskPathsFixture(tmp)
            task_paths.validate_identity(fx.task_dir, project="demo", task="t1")
            with self.assertRaises(TaskPathError):
                task_paths.validate_identity(fx.task_dir, project="demo", task="t2")
            with self.assertRaises(TaskPathError):
                task_paths.validate_identity(fx.task_dir, project="other", task="t1")


class ExplicitStateTest(unittest.TestCase):
    def test_unmanaged_fixture_path_is_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "tasks" / "demo-task" / "state.toml"
            path.parent.mkdir(parents=True)
            self.assertEqual(task_paths.validate_explicit_state(path), path)

    def test_unmanaged_symlinked_file_or_directory_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            fx = TaskPathsFixture(tmp)
            (fx.tmp / "scratch").mkdir()
            (fx.tmp / "scratch" / "state.toml").symlink_to(fx.outside / "victim.toml")
            (fx.tmp / "dirlink").symlink_to(fx.outside)
            for path in (fx.tmp / "scratch" / "state.toml", fx.tmp / "dirlink" / "state.toml"):
                with self.subTest(path=str(path)), self.assertRaises(TaskPathError):
                    task_paths.validate_explicit_state(path)

    def test_dotdot_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(TaskPathError):
                task_paths.validate_explicit_state(Path(tmp) / "a" / ".." / "state.toml")

    def test_managed_shape_gets_the_full_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            fx = TaskPathsFixture(tmp)
            (fx.kit / ".agent-state").mkdir(parents=True)
            (fx.kit / ".agent-state" / "demo").symlink_to(fx.outside)
            with self.assertRaises(TaskPathError):
                task_paths.validate_explicit_state(fx.task_dir / "state.toml")
            with self.assertRaises(TaskPathError):
                task_paths.validate_explicit_state(fx.kit / ".agent-state" / "demo" / "state.toml")


if __name__ == "__main__":
    unittest.main()
