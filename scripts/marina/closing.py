"""Pure G2 closing plan for one assignment.

Minimum tested Claude CLI version: 2.1.306 (session observation inputs).
"""

from __future__ import annotations

import dataclasses
import datetime

from scripts import status_claude
from scripts.marina import usage_limit as usage
from scripts.state import TERMINAL_STATES, Assignment, ReceiptSummary

SESSION_STATES = ("launched", "working", "waiting_approval")
RECEIPT_STATES = ("finished", "receipt_received", "receipt_validated")
_CLOSED_BY_STATUS = {
    "done": "accepted",
    "pending": "closed_pending",
    "needs_input": "closed_needs_input",
    "blocked": "closed_blocked",
}


@dataclasses.dataclass(frozen=True)
class CloseStep:
    to: str
    note: str = ""
    summary: ReceiptSummary | None = None


@dataclasses.dataclass(frozen=True)
class ClosePlan:
    steps: tuple[CloseStep, ...] = ()
    refusal: str | None = None


def closed_state(status: str) -> str:
    """The G2 state for a validated receipt status; KeyError for an unknown status."""

    return _CLOSED_BY_STATUS[status]


def _session_refusal(a: Assignment, observed: str | None, session: dict | None,
                     now: datetime.datetime) -> str | None:
    if a.native.platform == "unavailable":
        return None
    if not a.native.id:
        return "native id is empty"
    effective = status_claude.observed_state(a, session, at=now, classification=observed)
    if effective == "finished":
        return None
    if effective in ("working", "waiting_approval"):
        return "session still working"
    classification = status_claude.classify_session(session) if session is not None else observed
    if effective is None and classification == "finished":
        return "session idle within the launch grace"
    return "session state unknown"


def plan_close(a: Assignment, *, observed: str | None, session: dict | None,
               receipt_exists: bool | None, lint: tuple[list[str], ReceiptSummary | None] | None,
               usage_limit: usage.UsageLimit | None, now: datetime.datetime) -> ClosePlan:
    """Plan the supported closing steps using only the supplied evidence.

    A missing receipt observation or lint result ends the available prefix.
    The caller can collect more evidence or apply one step and plan again.
    """

    state = a.state
    if state in TERMINAL_STATES:
        return ClosePlan()

    steps: list[CloseStep] = []
    if state in SESSION_STATES:
        refusal = _session_refusal(a, observed, session, now)
        if refusal is not None:
            return ClosePlan(refusal=refusal)
        steps.append(CloseStep("finished"))
        state = "finished"
    elif state not in RECEIPT_STATES:
        return ClosePlan(refusal=f"nn={a.nn} is {state}; nothing to accept before launch")

    if state == "finished":
        if receipt_exists is None:
            return ClosePlan(tuple(steps))
        if not receipt_exists:
            steps.append(CloseStep("receipt_missing", usage.with_note("", usage_limit)))
            return ClosePlan(tuple(steps))
        steps.append(CloseStep("receipt_received"))
        state = "receipt_received"

    summary = a.receipt_summary
    if state == "receipt_received":
        if lint is None:
            return ClosePlan(tuple(steps))
        errors, summary = lint
        if errors:
            steps.append(CloseStep("receipt_invalid", usage.with_note(errors[0], usage_limit)))
            return ClosePlan(tuple(steps))
        if summary is None:
            return ClosePlan(tuple(steps), f"nn={a.nn} has no receipt_summary from receipt lint")
        steps.append(CloseStep("receipt_validated", summary=summary))

    if summary is None:
        return ClosePlan(refusal=f"nn={a.nn} is receipt_validated without a receipt_summary")
    steps.append(CloseStep(closed_state(summary.status)))
    return ClosePlan(tuple(steps))
