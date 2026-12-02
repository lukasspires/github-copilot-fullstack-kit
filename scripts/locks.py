#!/usr/bin/env python3
"""Task execution (L1), global admission (L2) and state (L3) locks.

Minimum tested Claude CLI version: none (no native CLI invoked).
"""

from __future__ import annotations

import errno
import datetime
import json
import math
import os
import stat
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from scripts import task_paths

try:
    import fcntl
except ImportError:
    fcntl = None


class LockTimeout(OSError):
    """The lock was still held at the deadline."""


class LockUnavailable(OSError):
    """A lock could not safely be used."""


_STATE_LOCK = ".state.lock"
RUN_LOCK_NAME = ".marina-run.lock"
_RUN_READY_NAME = ".marina-run.ready"
_local = threading.local()
_run_local = threading.local()
_admission_local = threading.local()


def _open_lock(path: Path, flags: int) -> int:
    if fcntl is None:
        raise LockUnavailable("locking requires fcntl.flock")
    try:
        return os.open(path, flags | getattr(os, "O_NOFOLLOW", 0), 0o600)
    except FileNotFoundError:
        raise
    except OSError as exc:
        raise LockUnavailable(f"cannot open lock {path}: {exc.strerror}") from exc


def _try_lock(fd: int, path: Path, *, shared: bool = False) -> bool:
    try:
        mode = fcntl.LOCK_SH if shared else fcntl.LOCK_EX
        fcntl.flock(fd, mode | fcntl.LOCK_NB)
    except OSError as exc:
        if exc.errno in (errno.EAGAIN, errno.EACCES):
            return False
        raise LockUnavailable(f"cannot acquire lock {path}: {exc.strerror}") from exc
    return True


def _verify_inode(fd: int, path: Path, *, directory: bool = False) -> None:
    try:
        opened, current = os.fstat(fd), os.lstat(path)
    except OSError as exc:
        raise LockUnavailable(f"cannot verify lock {path}: {exc.strerror}") from exc
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if not expected(current.st_mode) or not os.path.samestat(opened, current):
        raise LockUnavailable(f"lock inode changed: {path}")


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


@dataclass(frozen=True)
class RunHolder:
    pid: int | None
    started_at: str | None
    run_id: str | None
    live: bool


def _read_run(fd: int, *, locked: bool, pid_alive) -> tuple[RunHolder, bool]:
    payload = os.pread(fd, 4096, 0)
    try:
        info = json.loads(payload) if payload else {}
    except (ValueError, UnicodeError):
        info = {}
    if not isinstance(info, dict):
        info = {}
    pid = info.get("pid")
    pid = pid if type(pid) is int and pid > 0 else None
    started_at = info.get("started_at")
    started_at = started_at if isinstance(started_at, str) else None
    run_id = info.get("run_id")
    run_id = run_id if isinstance(run_id, str) and run_id else None
    legacy_live = run_id is None and pid is not None and pid_alive(pid)
    return RunHolder(pid, started_at, run_id, locked or legacy_live), bool(payload)


def _write_run(fd: int, payload: bytes) -> None:
    if os.pwrite(fd, payload, 0) != len(payload):
        raise LockUnavailable("incomplete run lock metadata write")
    os.ftruncate(fd, len(payload))
    os.fsync(fd)


def _publish_ready(task_dir: Path, run_id: str) -> int:
    """Publish a new inode locked exclusively by this run for its lifetime."""

    path = _task_file(task_dir / _RUN_READY_NAME, task_dir)
    fd, temporary = tempfile.mkstemp(prefix=f"{path.name}.", dir=task_dir)
    try:
        if not _try_lock(fd, path):
            raise LockUnavailable(f"cannot lock new run marker: {path}")
        _write_run(fd, run_id.encode("ascii"))
        os.replace(temporary, path)
    except BaseException:
        os.close(fd)
        with suppress(FileNotFoundError):
            os.unlink(temporary)
        raise
    return fd


def _is_ready(task_dir: Path, run_id: str) -> bool:
    path = _task_file(task_dir / _RUN_READY_NAME, task_dir)
    try:
        fd = _open_lock(path, os.O_RDONLY)
    except FileNotFoundError:
        return False
    try:
        # Other observers can share this probe. Only the run owns an exclusive flock.
        if _try_lock(fd, path, shared=True):
            return False
        _verify_inode(fd, path)
        expected = run_id.encode("utf-8", errors="surrogatepass")
        return os.pread(fd, len(expected) + 1, 0) == expected
    finally:
        os.close(fd)


class RunLock:
    """Own a persistent task inode; empty metadata denotes a clean release."""

    def __init__(self, path: Path, fd: int, run_id: str | None, ready_fd: int | None):
        self.path = path
        self._fd = fd
        self._pid = os.getpid()
        self.run_id = run_id
        self._ready_fd = ready_fd

    @classmethod
    def acquire(cls, task_dir: Path, *, recover: bool, confirm_recover: Callable[[RunHolder], bool] | None,
                run: bool = True, now=None, pid_alive=_pid_alive) -> RunLock:
        if getattr(_local, "pid", None) == os.getpid() or getattr(_admission_local, "pid", None) == os.getpid():
            raise LockUnavailable("run lock must be acquired before admission or state lock")
        task_dir = Path(task_dir).absolute()
        path = _task_file(task_dir / RUN_LOCK_NAME, task_dir)
        fd = _open_lock(path, os.O_CREAT | os.O_RDWR)
        ready_fd = None
        try:
            if not _try_lock(fd, path):
                raise LockUnavailable(f"marina run is active or another operation holds {path}")
            _verify_inode(fd, path)
            previous, has_metadata = _read_run(fd, locked=False, pid_alive=pid_alive)
            if previous.live:
                raise LockUnavailable(f"legacy lock {path} is held by live pid {previous.pid}")
            if previous.run_id is not None and _is_ready(task_dir, previous.run_id):
                raise LockUnavailable(f"previous run generation still holds its marker: {path}")
            if has_metadata and (not recover or confirm_recover is None or not confirm_recover(previous)):
                raise LockUnavailable(f"orphan run lock {path}; use `marina status` and reconcile before recovery")
            run_id = uuid.uuid4().hex if run else None
            with task_lock(task_dir):
                _verify_inode(fd, path)
                if run_id is not None:
                    started_at = (now or (lambda: datetime.datetime.now().astimezone()))().isoformat()
                    payload = json.dumps({"pid": os.getpid(), "started_at": started_at, "run_id": run_id})
                    ready_fd = _publish_ready(task_dir, run_id)
                    _write_run(fd, payload.encode("utf-8"))
            return cls(path, fd, run_id, ready_fd)
        except BaseException:
            if ready_fd is not None:
                os.close(ready_fd)
            os.close(fd)
            raise

    @classmethod
    def holder(cls, task_dir: Path, *, pid_alive=_pid_alive) -> RunHolder:
        task_dir = Path(task_dir).absolute()
        path = _task_file(task_dir / RUN_LOCK_NAME, task_dir)
        try:
            fd = _open_lock(path, os.O_RDONLY)
        except FileNotFoundError:
            return RunHolder(None, None, None, False)
        try:
            locked = not _try_lock(fd, path, shared=True)
            _verify_inode(fd, path)
            holder, _ = _read_run(fd, locked=locked, pid_alive=pid_alive)
            if holder.run_id is not None:
                # L1 alone can belong to a recovering successor. Verify the generation separately.
                live = locked and holder.pid is not None and _is_ready(task_dir, holder.run_id)
                return RunHolder(holder.pid, holder.started_at, holder.run_id, live)
            return holder
        finally:
            os.close(fd)

    def release(self) -> None:
        if self._fd is None or self._pid != os.getpid():
            return
        fd, self._fd = self._fd, None
        ready_fd, self._ready_fd = self._ready_fd, None
        try:
            with task_lock(self.path.parent):
                _verify_inode(fd, self.path)
                holder, _ = _read_run(fd, locked=True, pid_alive=_pid_alive)
                if holder.run_id != self.run_id:
                    raise LockUnavailable(f"run lock owner changed: {self.path}")
                if ready_fd is not None:
                    ready_path = _task_file(self.path.parent / _RUN_READY_NAME, self.path.parent)
                    _verify_inode(ready_fd, ready_path)
                    _write_run(fd, b"")
                    ready_path.unlink()
                    os.close(ready_fd)
                    ready_fd = None
                os.close(fd)
                fd = None
        finally:
            if ready_fd is not None:
                os.close(ready_fd)
            if fd is not None:
                os.close(fd)


@contextmanager
def run_guard(task_dir: Path, *, run: bool = False, recover: bool = False, confirm_recover=None,
              now=None, pid_alive=_pid_alive):
    """Share L1 with internal calls on this thread for the same task."""

    task_dir = Path(task_dir).absolute()
    directory = _task_file(task_dir / RUN_LOCK_NAME, task_dir).parent.resolve()
    owner = getattr(_run_local, "owner", None)
    if owner is not None and owner._pid == os.getpid():
        if run or owner.path.parent.resolve() != directory:
            raise LockUnavailable(f"nested run lock for {task_dir}")
        yield owner
        return
    owner = RunLock.acquire(task_dir, recover=recover, confirm_recover=confirm_recover, run=run,
                            now=now, pid_alive=pid_alive)
    _run_local.owner = owner
    try:
        yield owner
    finally:
        del _run_local.owner
        owner.release()


@contextmanager
def admission_lock(kit_root: Path, *, timeout: float = 10.0, sleep=time.sleep, monotonic=time.monotonic):
    """Acquire L2 on the existing state directory itself."""

    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("admission lock timeout must be positive and finite")
    pid = os.getpid()
    if getattr(_local, "pid", None) == pid or getattr(_admission_local, "pid", None) == pid:
        raise LockUnavailable("admission lock must be acquired before state lock and cannot nest")
    directory = task_paths.state_directory(kit_root)
    try:
        fd = _open_lock(directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    except FileNotFoundError as exc:
        raise LockUnavailable(f"admission directory does not exist: {directory}") from exc
    try:
        deadline = monotonic() + timeout
        while not _try_lock(fd, directory):
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise LockTimeout(f"timed out acquiring admission lock {directory}")
            sleep(min(0.05, remaining))
        _verify_inode(fd, directory, directory=True)
        _admission_local.pid = pid
        try:
            yield
        finally:
            del _admission_local.pid
    finally:
        os.close(fd)


def _task_file(path: Path, within: Path) -> Path:
    if ".." in within.parts or task_paths.STATE_DIR in within.parts:
        task_paths.validate_explicit_state(within / task_paths.STATE_FILE)
    return task_paths.validate_task_file(path, task_dir=within)


def atomic_write_text(path: Path, text: str, *, within: Path) -> None:
    """Publish a complete UTF-8 snapshot in a checked task directory."""

    within = Path(within).absolute()
    path = _task_file(path, within)
    try:
        mode = stat.S_IMODE(path.stat().st_mode)
    except FileNotFoundError:
        mode = None

    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=within)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as stream:
            stream.write(text)
            stream.flush()
            if mode is not None:
                os.chmod(temporary, mode)
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        # The replace has already committed. Some filesystems do not support directory fsync.
        with suppress(OSError):
            directory = os.open(within, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
    finally:
        with suppress(FileNotFoundError):
            os.unlink(temporary)


@contextmanager
def task_lock(task_dir: Path, *, timeout: float = 10.0,
              sleep=time.sleep, monotonic=time.monotonic):
    """Acquire the persistent L3 inode, with bounded nonblocking retries."""

    if fcntl is None:
        raise LockUnavailable("state locking requires fcntl.flock")
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("state lock timeout must be positive and finite")

    task_dir = Path(task_dir).absolute()
    path = _task_file(task_dir / _STATE_LOCK, task_dir)
    pid = os.getpid()
    if getattr(_local, "pid", None) == pid:
        raise LockUnavailable(f"nested state transaction for {task_dir}")

    try:
        fd = os.open(path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    except OSError as exc:
        raise LockUnavailable(f"cannot open state lock {path}: {exc.strerror}") from exc
    try:
        deadline = monotonic() + timeout
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                if exc.errno not in (errno.EAGAIN, errno.EACCES, errno.EINTR):
                    raise LockUnavailable(f"cannot acquire state lock {path}: {exc.strerror}") from exc
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise LockTimeout(f"timed out acquiring state lock {path}") from exc
                if exc.errno != errno.EINTR:
                    sleep(min(0.05, remaining))
        try:
            opened, current = os.fstat(fd), os.lstat(path)
        except OSError as exc:
            raise LockUnavailable(f"cannot verify state lock {path}: {exc.strerror}") from exc
        if not stat.S_ISREG(current.st_mode) or not os.path.samestat(opened, current):
            raise LockUnavailable(f"state lock inode changed: {path}")
        _local.pid = pid
        try:
            yield
        finally:
            del _local.pid
    finally:
        os.close(fd)
