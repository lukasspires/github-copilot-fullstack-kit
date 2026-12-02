#!/usr/bin/env python3
"""scripts/gate.py — G3 predicate evaluator: P_writer, P_reader, P_progresso.

Implements docs/agent-workflow.md's "Dependency graph between assignments
(G3)" table and docs/plano-estado-estruturado-e-grafos.md §5/§6.1 for a
*proposed* new node (role, edge, predecessor, targets) that does not exist
in `state.toml` yet. Answers yes/no with reasons only — never creates a
node, never transitions anything, never launches a session. `state add`
(scripts/state) is the only thing that actually reserves a node, and only
after `gate` (or marina's own judgment) says yes.

Minimum tested Claude CLI version: 2.1.306 (read-only manager inventory
for automated admission and launch).

Read-only: never writes anything, never invokes `subprocess` directly
(the only process invocation anywhere in this module's own import chain is
inside scripts.common.list_manager_sessions, itself read-only:
`claude agents --json --all`). See tests/test_gate.py::NeverWritesTest for
a source-grep demonstration. The CLI also reads (never writes) the
project's `coordinator.toml` through scripts.marina.coordinator.load.

Managed task discovery reads every project's state under the kit's
`.agent-state` directory. `load_task_docs` remains available for callers
that explicitly inspect a local tasks directory.
"""

from __future__ import annotations

import argparse
import dataclasses
import tomllib
import datetime
import sys
from pathlib import Path
from subprocess import TimeoutExpired
from typing import Callable, Iterable

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts import common, status_claude, task_paths
from scripts.marina import coordinator as coordinator_mod
from scripts.marina.coordinator import Coordinator
from scripts.state import (
    Assignment, Event, NativeMeta, StateDoc, StateError, read_state, replaced_node, reviewed_writer,
)
from scripts.state.model import (
    ASSIGNMENT_TYPES,
    EDGES,
    TERMINAL_STATES,
    InvalidTargetsError,
    mode_for_role,
)
from scripts.state_lint import check_edge_compatibility

# Overlap ratio (|intersection| / |union| of normalized risk titles) at or
# above which two rounds' risks_digest are considered "the same findings,
# no new evidence" (plan §6.1). Not specified numerically by the plan;
# documented here as the one tunable constant of the whole predicate.
RISKS_OVERLAP_THRESHOLD = 0.5

# Below this ratio two rounds' findings count as progress; between it and
# RISKS_OVERLAP_THRESHOLD lies the gray zone (spec 3.3, "Faixa cinzenta").
# Only reported in P_progresso's reasons for now: with max_corrections <= 1
# the runner never reaches a second consecutive FAIL it could act on.
RISKS_OVERLAP_LOWER_THRESHOLD = 0.25


@dataclasses.dataclass
class GateResult:
    allowed: bool
    reasons: list[str]
    notes: list[str] = dataclasses.field(default_factory=list)

    def __bool__(self) -> bool:  # pragma: no cover - convenience only
        return self.allowed


# --------------------------------------------------------------------------
# Cross-task discovery (P_writer/P_reader scope, plan §5 D2).
# --------------------------------------------------------------------------


def _read_task_state(path: Path) -> StateDoc:
    try:
        return read_state(path)
    except InvalidTargetsError as exc:
        raise InvalidTargetsError(f"cannot read task state {path}: {exc}") from exc


def load_task_docs(tasks_root: str | Path, *, exclude_slug: str | None = None) -> list[StateDoc]:
    """Read every `<tasks_root>/*/state.toml`, skipping `exclude_slug`.

    Missing directories produce an empty list. Refuse an invalid managed
    path before reading it; malformed sibling documents still raise
    `StateError` so the gate cannot ignore potentially active writers.
    """

    root = Path(tasks_root)
    managed = task_paths.STATE_DIR in root.parts
    if managed:
        if ".." in root.parts or root.name != task_paths.TASKS_DIR or root.parent.parent.name != task_paths.STATE_DIR:
            raise task_paths.TaskPathError(f"not a canonical tasks directory: {root}")
        root = task_paths.tasks_directory(root.parents[2], root.parent.name)
    else:
        if root.is_symlink():
            raise task_paths.TaskPathError(f"tasks directory is a symlink, refusing it: {root}")
        if not root.is_dir():
            return []
    docs: list[StateDoc] = []
    for candidate in task_paths.state_candidates(root):
        state_path = task_paths.validate_explicit_state(candidate)
        if not state_path.exists():
            continue
        doc = _read_task_state(state_path)
        if managed:
            task_paths.validate_identity(state_path.parent, project=doc.task.project, task=doc.task.slug)
        if exclude_slug is not None and doc.task.slug == exclude_slug:
            continue
        docs.append(doc)
    return docs


def load_all_task_docs(kit_root: Path, *, exclude_state: Path | None) -> list[StateDoc]:
    """Read every managed task except the exact state path supplied by the caller."""

    namespace = task_paths.state_directory(kit_root)
    excluded = exclude_state.resolve() if exclude_state is not None else None
    try:
        projects = sorted(namespace.iterdir())
    except FileNotFoundError:
        return []
    docs = []
    for project in projects:
        if not (project.is_symlink() or project.is_dir()):
            continue
        tasks = task_paths.tasks_directory(kit_root, project.name)
        for candidate in task_paths.state_candidates(tasks):
            try:
                path = task_paths.validate_explicit_state(candidate)
                if path.resolve() == excluded:
                    continue
                try:
                    doc = _read_task_state(path)
                except FileNotFoundError:
                    continue
                task_paths.validate_identity(path.parent, project=doc.task.project, task=doc.task.slug)
                docs.append(doc)
            except (task_paths.TaskPathError, InvalidTargetsError):
                raise
            except (StateError, OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
                raise StateError(f"cannot read task state {candidate} ({type(exc).__name__})") from exc
    return docs


def overlapping_targets(left: Iterable[str], right: Iterable[str]) -> list[str]:
    others = tuple(right)
    return sorted({a for a in left if any(task_paths.paths_overlap(a, b) for b in others)})


def _scope_source(doc: StateDoc) -> Path:
    return Path(task_paths.STATE_DIR) / doc.task.project / task_paths.TASKS_DIR / doc.task.slug / task_paths.STATE_FILE


def _validate_targets(targets: list[str], source: str) -> None:
    if not targets:
        raise StateError(f"{source}: scope requires at least one absolute target")
    for target in targets:
        try:
            task_paths.normalize_target(target)
        except task_paths.TaskPathError as exc:
            raise StateError(f"{source}: scope requires absolute target paths") from exc


def _validate_assignment_scope(doc: StateDoc, node: Assignment) -> None:
    source = f"{_scope_source(doc)} nn={node.nn}"
    if not isinstance(node.role, str) or not node.role or node.mode != mode_for_role(node.role):
        raise StateError(f"{source}: mode does not match role")
    _validate_targets(node.targets, source)


def _validate_open_scopes(docs: Iterable[StateDoc]) -> None:
    for doc in docs:
        for node in doc.assignments:
            if node.state not in TERMINAL_STATES:
                _validate_assignment_scope(doc, node)


def _node_hits(docs: Iterable[StateDoc], targets: Iterable[str], *, mode: str) -> list[str]:
    targets = tuple(targets)
    hits: list[str] = []
    for doc in docs:
        for a in doc.assignments:
            if a.mode == mode and a.state not in TERMINAL_STATES:
                overlap = overlapping_targets(a.targets, targets)
                if not overlap:
                    continue
                hits.append(
                    f"active {mode} nn={a.nn} (state={a.state!r}) in task {doc.task.project}/{doc.task.slug} "
                    f"on overlapping targets {overlap}"
                )
    return hits


def active_writer_hits(docs: Iterable[StateDoc], targets: Iterable[str]) -> list[str]:
    """Unclosed writer nodes (any task) whose targets overlap the proposal."""

    return _node_hits(docs, targets, mode="writer")


# --------------------------------------------------------------------------
# P0 (always): edge/predecessor legality — reuses state_lint's own
# edge_compatibility check by staging the candidate node in a throwaway
# copy of the document, rather than re-deriving the G3 table a second time.
# --------------------------------------------------------------------------


def _now() -> datetime.datetime:
    return datetime.datetime.now().astimezone()


def stage_candidate(
    doc: StateDoc, *, role: str, type_: str, edge: str, predecessor: int, targets: Iterable[str]
) -> Assignment:
    """Build a throwaway `reserved` Assignment for `nn = doc.task.next_nn`.

    Never appended to `doc` itself, never written anywhere; only used to
    let `state_lint.check_edge_compatibility` evaluate the proposed edge
    without duplicating that table here.
    """

    return Assignment(
        nn=doc.task.next_nn,
        role=role,
        type=type_,
        mode=mode_for_role(role),
        edge=edge,
        predecessor=predecessor,
        targets=list(targets),
        title="",
        state="reserved",
        handoff="",
        receipt="",
        git_before="",
        allowlist=[],
        native=NativeMeta(platform="claude"),
        events=[Event(at=_now(), from_="", to="reserved", by="gate")],
    )


def check_p0(
    doc: StateDoc, *, role: str, type_: str, edge: str, predecessor: int, targets: Iterable[str]
) -> tuple[list[str], Assignment | None]:
    """P0's graph-legality half: edge known, type known, predecessor exists
    (or 0), G3 table respected for the proposed edge.

    Deliberately narrower than plan §5's full P0 text ("handoff do novo nó
    completo e legível; perfil e instruções do alvo existem; diretório de
    receipt existe; receipt do novo NN não existe; executáveis dos checks
    resolvem"): `gate` is evaluated *before* the node exists (it decides
    whether `state add` should even create it), and every one of those
    remaining P0 items is only meaningful for a node that already has an
    `nn` and a handoff written against it — which is exactly why the plan
    says "(= preflight; gate apenas confirma que rodará)". Re-checking
    them here would either duplicate `preflight` on a node that does not
    exist yet, or require guessing a handoff that has not been written.
    `preflight` (already implemented, Etapa 1) is what actually enforces
    that half of P0, immediately after `state add` reserves the node this
    function said `yes` to.
    """

    if edge not in EDGES:
        return [f"unknown edge: {edge!r}"], None
    if type_ not in ASSIGNMENT_TYPES:
        return [f"unknown type: {type_!r}"], None
    if predecessor != 0 and not any(a.nn == predecessor for a in doc.assignments):
        return [f"predecessor nn={predecessor} does not exist in task {doc.task.slug!r}"], None

    candidate = stage_candidate(doc, role=role, type_=type_, edge=edge, predecessor=predecessor, targets=targets)
    staged = StateDoc(schema=doc.schema, task=doc.task, assignments=[*doc.assignments, candidate])
    errors = check_edge_compatibility(staged)
    prefix = f"nn={candidate.nn}:"
    return [e for e in errors if e.startswith(prefix)], candidate


# --------------------------------------------------------------------------
# P_progresso (plan §6.1) — only relevant for edge == "corrige".
# --------------------------------------------------------------------------


def risks_overlap_ratio(previous: list[str], new: list[str]) -> float | None:
    """|intersection| / |union| of two rounds' normalized risk titles, or
    `None` when either round reported none (nothing to compare)."""

    prev_set, new_set = set(previous), set(new)
    if not prev_set or not new_set:
        return None
    return len(prev_set & new_set) / len(prev_set | new_set)


def classify_overlap(ratio: float | None) -> str:
    """"no_progress" at or above RISKS_OVERLAP_THRESHOLD, "gray" from
    RISKS_OVERLAP_LOWER_THRESHOLD up to it, "progress" below (or `None`)."""

    if ratio is None or ratio < RISKS_OVERLAP_LOWER_THRESHOLD:
        return "progress"
    if ratio >= RISKS_OVERLAP_THRESHOLD:
        return "no_progress"
    return "gray"


def risks_overlap_substantially(previous: list[str], new: list[str]) -> bool:
    """True iff `previous`/`new` (already-normalized risk titles) share
    "the same findings" per plan §6.1 — no new evidence between rounds."""

    return classify_overlap(risks_overlap_ratio(previous, new)) == "no_progress"


def _format_ratio(ratio: float | None) -> str:
    return "n/a" if ratio is None else f"{ratio:.2f}"


def find_fail_review_chain(doc: StateDoc, reviewer_nn: int) -> list[Assignment]:
    """Walk the correction loop backward from a `reviewer` FAIL node.

    Returns the chain of consecutive `reviewer`-FAIL nodes, most-recent
    first (`chain[0]` is `reviewer_nn` itself), stopping as soon as the
    predecessor writer's own `edge` is not `corrige` (i.e. the chain's
    first round). Empty if `reviewer_nn` is not itself an `accepted`
    `reviewer` node with `verdict == "FAIL"`. A `substitui` node is walked
    as the node it replaces, so a replaced reviewer or `corrige` does not
    break the chain.
    """

    chain: list[Assignment] = []
    current = doc.get_assignment(reviewer_nn)
    while (
        current.role == "reviewer"
        and current.receipt_summary is not None
        and current.receipt_summary.verdict == "FAIL"
    ):
        chain.append(current)
        if replaced_node(doc, current).predecessor == 0:
            break
        writer = reviewed_writer(doc, current)
        original = replaced_node(doc, writer)
        if original.edge != "corrige" or original.predecessor == 0:
            break
        current = doc.get_assignment(original.predecessor)
    return chain


def evaluate_p_progresso(doc: StateDoc, *, reviewer_nn: int, user_decided: bool) -> GateResult:
    """P_progresso for a proposed `corrige` whose predecessor is `reviewer_nn`."""

    chain = find_fail_review_chain(doc, reviewer_nn)
    if not chain:
        return GateResult(
            False, [f"nn={reviewer_nn} is not an accepted reviewer node with verdict='FAIL'; corrige does not apply"]
        )
    if len(chain) < 2:
        return GateResult(True, [])

    latest, previous = chain[0], chain[1]
    ratio = risks_overlap_ratio(previous.receipt_summary.risks_digest, latest.receipt_summary.risks_digest)
    band = classify_overlap(ratio)
    if band == "no_progress":
        return GateResult(
            False,
            [
                f"no progress: risks_digest of nn={latest.nn} substantially overlaps nn={previous.nn}'s "
                f"(overlap ratio {_format_ratio(ratio)}: same findings, no new evidence) "
                "— offer `analisa` instead of `corrige`"
            ],
        )
    if not user_decided:
        if band == "gray":
            overlap = (
                f"overlap ratio {_format_ratio(ratio)} is in the gray zone "
                f"[{RISKS_OVERLAP_LOWER_THRESHOLD:g}, {RISKS_OVERLAP_THRESHOLD:g})"
            )
        else:
            overlap = f"overlap ratio {_format_ratio(ratio)} indicates progress"
        return GateResult(
            False,
            [
                f"second consecutive FAIL in this chain (nn={latest.nn}); an explicit user decision "
                f"must be recorded in the journal before `corrige` is allowed again; {overlap}"
            ],
        )
    return GateResult(True, [])


# --------------------------------------------------------------------------
# P_writer / P_reader (plan §5).
# --------------------------------------------------------------------------


def _is_coordinator(session: dict, coordinator: Coordinator | None) -> bool:
    """The manager item is the registered coordinator: same `sessionId` and same `pid`."""

    return (
        coordinator is not None
        and session.get("sessionId") == coordinator.session_id
        and session.get("pid") == coordinator.pid
    )


def collect_sessions(list_sessions: Callable[[], list[dict]]) -> tuple[list[dict] | None, str | None]:
    """Collect external evidence outside L2/L3 and sanitize failure details."""

    try:
        return list_sessions(), None
    except (common.ManagerUnavailable, common.ManagerSchemaError, TimeoutExpired, OSError) as exc:
        return None, f"native manager unavailable ({type(exc).__name__})"


def session_hits(docs: Iterable[StateDoc], targets: Iterable[str], *, mode: str,
                 sessions: list[dict] | None, manager_error: str | None,
                 coordinator: Coordinator | None) -> GateResult:
    """Reconcile manager identities to stored targets, including closed nodes."""

    if manager_error or sessions is None:
        return GateResult(False, [manager_error or "native manager unavailable"])
    if not isinstance(sessions, list):
        return GateResult(False, ["native manager returned an invalid session inventory"])
    docs, targets = list(docs), list(targets)
    reasons, notes = [], []
    assignments = [(doc, a) for doc in docs for a in doc.assignments if a.native.platform == "claude"]
    for session in sessions:
        try:
            classification = status_claude.classify_session(session)
            if not isinstance(session["name"], str):
                raise common.ManagerSchemaError("invalid session name")
            if session.get("cwd") is not None:
                task_paths.normalize_target(session["cwd"])
        except (common.ManagerSchemaError, task_paths.TaskPathError, TypeError):
            return GateResult(False, ["native manager returned an invalid session entry"])
        if classification == "finished":
            continue
        identity = (session.get("id"), session.get("sessionId"))
        identified = [(doc, a) for doc, a in assignments if a.native.id and a.native.id in identity]
        known = identified or [(doc, a) for doc, a in assignments if not a.native.id and a.title == session["name"]]
        try:
            for doc, a in known:
                _validate_assignment_scope(doc, a)
        except StateError as exc:
            return GateResult(False, [str(exc)], notes)
        overlapping = any((mode == "writer" or a.mode == "writer") and overlapping_targets(a.targets, targets)
                          for _, a in known)
        label = repr(str(session["name"])[:120])
        if overlapping:
            reasons.append(f"native session {label} is {classification} on overlapping targets")
            continue
        if identified:
            continue
        cwd = session.get("cwd")
        if cwd is None:
            candidates = [doc for doc in docs if session["name"].startswith(f"{doc.task.slug} —")]
            try:
                for doc in candidates:
                    _validate_targets(doc.task.targets, f"{_scope_source(doc)} [task]")
            except StateError as exc:
                return GateResult(False, [str(exc)], notes)
            if any(overlapping_targets(doc.task.targets, targets) for doc in candidates):
                reasons.append(f"native session {label} is {classification} with unknown target")
            continue
        if not overlapping_targets([cwd], targets):
            continue
        if _is_coordinator(session, coordinator):
            notes.append(f"coordinator session {coordinator.session_id[:8]} ignored")
        else:
            reasons.append(f"unknown {classification} session with cwd in the new node's targets: {label}")
    return GateResult(not reasons, reasons, notes)


def check_existing_node(state_path: Path, doc: StateDoc, node: Assignment, *, kit_root: Path,
                        sessions: list[dict] | None, manager_error: str | None) -> GateResult:
    """Refuse launch of an old reservation if it conflicts at preparation or launch."""

    if node.native.platform != "claude":
        return GateResult(False, ["manual fallback reservations cannot launch a Claude session"])
    try:
        _validate_assignment_scope(doc, node)
        peers = load_all_task_docs(kit_root, exclude_state=state_path)
        others = dataclasses.replace(doc, assignments=[a for a in doc.assignments if a.nn != node.nn])
        others = [others, *peers]
        _validate_open_scopes(others)
        reasons = active_writer_hits(others, node.targets)
        if node.mode == "writer":
            reasons += _node_hits(others, node.targets, mode="reader")
        evidence = session_hits([doc, *peers], node.targets, mode=node.mode, sessions=sessions,
                                manager_error=manager_error, coordinator=coordinator_mod.load(kit_root, doc.task.project))
    except (StateError, task_paths.TaskPathError, OSError) as exc:
        return GateResult(False, [str(exc)])
    reasons.extend(evidence.reasons)
    return GateResult(not reasons, reasons, evidence.notes)


def evaluate_gate(
    doc: StateDoc,
    *,
    role: str,
    type_: str,
    edge: str,
    predecessor: int,
    targets: Iterable[str],
    sibling_docs: Iterable[StateDoc] = (),
    git_diff_acknowledged: bool = False,
    user_decided: bool = False,
    list_sessions: Callable[[], list[dict]] | None = None,
    sessions: list[dict] | None = None,
    manager_error: str | None = None,
    platform: str = "claude",
    coordinator: Coordinator | None = None,
) -> GateResult:
    """Evaluate P0 + the relevant predicate(s) for a proposed new node.

    Never creates, transitions or launches anything; `state add` is the
    only thing that actually reserves the node once this returns
    `allowed=True`.

    `coordinator` (the project's registered coordinator session, see
    scripts/marina/coordinator.py) exempts exactly one session from the
    unknown-working-session check: the one whose `sessionId` *and* `pid`
    both equal the registration. Every other check is unchanged.
    """

    targets = list(targets)
    all_docs = [doc, *sibling_docs]
    try:
        _validate_targets(targets, "proposed assignment")
        _validate_open_scopes(all_docs)
    except StateError as exc:
        return GateResult(False, [str(exc)])
    reasons, _ = check_p0(doc, role=role, type_=type_, edge=edge, predecessor=predecessor, targets=targets)
    notes: list[str] = []
    mode = mode_for_role(role)

    reasons += active_writer_hits(all_docs, targets)

    if mode == "writer":
        pred = next((a for a in doc.assignments if a.nn == predecessor), None)
        if pred is not None:
            if pred.state not in TERMINAL_STATES:
                reasons.append(f"predecessor nn={predecessor} is not closed (state={pred.state!r})")
        if not git_diff_acknowledged:
            reasons.append(
                "git status/diff since the last writer's git_before has not been acknowledged by the caller"
            )
        reasons += _node_hits(all_docs, targets, mode="reader")

    if list_sessions is not None:
        sessions, manager_error = collect_sessions(list_sessions)
    if platform == "claude" or sessions is not None:
        result = session_hits(all_docs, targets, mode=mode, sessions=sessions,
                              manager_error=manager_error, coordinator=coordinator)
        reasons.extend(result.reasons)
        notes.extend(result.notes)
    elif manager_error or sessions is None:
        notes.append("native manager unavailable; this reservation records a manual fallback only")

    if edge == "corrige":
        progresso = evaluate_p_progresso(doc, reviewer_nn=predecessor, user_decided=user_decided)
        reasons += progresso.reasons

    return GateResult(allowed=not reasons, reasons=reasons, notes=notes)


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="gate", description="Answer yes/no (with reasons) for a proposed new G3 node. Never writes anything."
    )
    parser.add_argument("--state", required=True, help="path to the task's own state.toml")
    parser.add_argument("--tasks-root", default=None, help=".agent-state/<project>/tasks/ (for cross-task P_writer)")
    parser.add_argument("--role", required=True)
    parser.add_argument("--type", required=True, dest="type_")
    parser.add_argument("--edge", required=True)
    parser.add_argument("--predecessor", required=True, type=int)
    parser.add_argument("--target", action="append", required=True, dest="targets")
    parser.add_argument("--git-diff-acknowledged", action="store_true")
    parser.add_argument("--user-decided", action="store_true")
    args = parser.parse_args(argv)

    try:
        state_path = task_paths.validate_explicit_state(args.state)
        doc = _read_task_state(state_path)
        if task_paths.STATE_DIR in state_path.parts:
            task_paths.validate_identity(state_path.parent, project=doc.task.project, task=doc.task.slug)
    except task_paths.TaskPathError as exc:
        print(f"REFUSE\n  - task path refused: {exc}")
        return 1
    except InvalidTargetsError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except (StateError, OSError, tomllib.TOMLDecodeError, UnicodeError, TypeError, KeyError, AttributeError) as exc:
        print(f"error: cannot read task state {state_path} ({type(exc).__name__})", file=sys.stderr)
        return 2

    try:
        managed = task_paths.STATE_DIR in state_path.parts
        kit_root = state_path.parents[4] if managed else Path(doc.task.kit_root)
        if managed:
            sibling_docs = load_all_task_docs(kit_root, exclude_state=state_path)
        else:
            sibling_docs = load_task_docs(args.tasks_root, exclude_slug=doc.task.slug) if args.tasks_root else []
    except (task_paths.TaskPathError, StateError, OSError) as exc:
        print(f"REFUSE\n  - cannot load sibling tasks: {exc}")
        return 1

    sessions, manager_error = collect_sessions(common.list_manager_sessions)
    try:
        result = evaluate_gate(
            doc,
            role=args.role,
            type_=args.type_,
            edge=args.edge,
            predecessor=args.predecessor,
            targets=args.targets,
            sibling_docs=sibling_docs,
            git_diff_acknowledged=args.git_diff_acknowledged,
            user_decided=args.user_decided,
            sessions=sessions,
            manager_error=manager_error,
            coordinator=coordinator_mod.load(kit_root, doc.task.project),
        )
    except task_paths.TaskPathError as exc:
        print(f"REFUSE\n  - {exc}")
        return 1
    for note in result.notes:
        print(f"NOTE: {note}")
    if result.allowed:
        print("ALLOW")
        return 0
    print("REFUSE")
    for reason in result.reasons:
        print(f"  - {reason}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
