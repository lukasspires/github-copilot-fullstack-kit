#!/usr/bin/env python3
"""Reserve a node only after serialized, kit-wide admission.

Minimum tested Claude CLI version: none (uses supplied manager evidence).
"""

from __future__ import annotations

import datetime
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator, TypeVar

from scripts import gate, handoff_sync, locks, task_paths
from scripts.marina import coordinator
from scripts.state import Assignment, StateDoc, StateError, add_assignment, update_state
from scripts.state.model import InvalidTargetsError


@dataclass
class AdmissionResult:
    allowed: bool
    reasons: list[str]
    notes: list[str]
    assignment: Assignment | None = None


T = TypeVar("T")


def update_session_claim(state_path: Path, *, kit_root: Path,
                         mutate: Callable[[StateDoc, list[StateDoc]], T]) -> T:
    """Serialize kit-wide ID claims through publication under L3.

    The caller already owns L1 and has collected any manager evidence.
    """

    with locks.admission_lock(kit_root):
        peers = gate.load_all_task_docs(kit_root, exclude_state=state_path)
        return update_state(state_path, lambda doc: mutate(doc, peers))


def other_claude_nodes(doc: StateDoc, peers: list[StateDoc], nn: int) -> Iterator[tuple[StateDoc, Assignment]]:
    for task_doc in (doc, *peers):
        for node in task_doc.assignments:
            if node.native.platform == "claude" and (task_doc is not doc or node.nn != nn):
                yield task_doc, node


def session_owner_conflict(doc: StateDoc, peers: list[StateDoc], nn: int, identities: tuple[str, ...]) -> str:
    for task_doc, node in other_claude_nodes(doc, peers, nn):
        if node.native.id in identities:
            return f"native ID already recorded in {task_doc.task.project}/{task_doc.task.slug} nn={node.nn:02d}"
    return ""


def manager_session_identities(session: dict) -> tuple[str, ...]:
    identities = (session.get("id"), session.get("sessionId"))
    return tuple(value for value in identities if isinstance(value, str) and value)


def admit_node(state_path: Path, *, kit_root: Path, role: str, type_: str, edge: str, predecessor: int,
               targets: list[str], allowlist: list[str], sessions: list[dict] | None, manager_error: str | None,
               platform: str, reason: str, git_diff_acknowledged: bool, user_decided: bool, by: str, note: str,
               at: datetime.datetime, _validate_snapshot: Callable[[], str] | None = None) -> AdmissionResult:
    """Use fresh task and peer snapshots and commit the reservation before releasing L2."""

    try:
        task_dir = task_paths.task_dir_for_state(state_path, kit_root=kit_root)
        state_path, kit_root = task_dir / task_paths.STATE_FILE, task_dir.parents[3]
        if not targets:
            raise StateError("admission requires at least one target")
        for target in targets:
            task_paths.normalize_target(target)
        with locks.run_guard(task_dir), locks.admission_lock(kit_root):
            peers = gate.load_all_task_docs(kit_root, exclude_state=state_path)
            registered = coordinator.load(kit_root, task_dir.parent.parent.name)

            def reserve(doc):
                handoff_sync.validate_task_document(state_path, doc, kit_root)
                result = gate.evaluate_gate(
                    doc, role=role, type_=type_, edge=edge, predecessor=predecessor, targets=targets,
                    sibling_docs=peers, git_diff_acknowledged=git_diff_acknowledged, user_decided=user_decided,
                    sessions=sessions, manager_error=manager_error, platform=platform, coordinator=registered,
                )
                if not result.allowed:
                    return AdmissionResult(False, result.reasons, result.notes)
                if _validate_snapshot is not None:
                    refusal = _validate_snapshot()
                    if refusal:
                        return AdmissionResult(False, [refusal], result.notes)
                assignment = add_assignment(
                    doc, role=role, type_=type_, edge=edge, predecessor=predecessor, targets=targets,
                    allowlist=allowlist, platform=platform, reason=reason, by=by, note=note, at=at,
                )
                handoff_sync.validate_task_paths(state_path, doc, assignment, kit_root)
                return AdmissionResult(True, [], result.notes, assignment)

            try:
                return update_state(state_path, reserve)
            except InvalidTargetsError as exc:
                return AdmissionResult(False, [f"cannot read task state {state_path}: {exc}"], [])
    except (StateError, handoff_sync.HandoffError, task_paths.TaskPathError, OSError) as exc:
        return AdmissionResult(False, [str(exc)], [])
    except (tomllib.TOMLDecodeError, UnicodeError, TypeError, KeyError, AttributeError) as exc:
        return AdmissionResult(False, [f"cannot read task state {state_path} ({type(exc).__name__})"], [])
