"""Direct tests of the pure assignment closing plan."""

from __future__ import annotations

import copy
import datetime
import unittest

from scripts.marina.closing import ClosePlan, CloseStep, plan_close
from scripts.state import Assignment, ReceiptSummary
from scripts.state.model import Event, NativeMeta

AT = datetime.datetime(2026, 11, 16, 10, 0, tzinfo=datetime.timezone.utc)


def assignment(state: str = "launched") -> Assignment:
    return Assignment(
        nn=1, role="reviewer", type="revisão", mode="reader", edge="revisa_direta",
        predecessor=0, targets=["/target"], title="t1 — reviewer — 01 — revisão",
        state=state, handoff="01-reviewer-handoff.md", receipt="01-reviewer-receipt.md",
        git_before="", allowlist=[], native=NativeMeta("claude", id="abcd1234"),
        events=[Event(AT, "prepared", "launched", "test")],
    )


def plan(a: Assignment, **observations) -> ClosePlan:
    evidence = dict(observed=None, session=None, receipt_exists=None, lint=None, usage_limit=None, now=AT)
    return plan_close(a, **(evidence | observations))


class ClosePlanTests(unittest.TestCase):
    def test_native_terminal_state_with_receipt_plans_the_whole_batch(self):
        a = assignment()
        before = copy.deepcopy(a)
        session = {"id": "abcd1234", "name": a.title, "cwd": "/kit", "kind": "background",
                   "state": "done", "status": "idle"}
        summary = ReceiptSummary("done", verdict="FAIL", profile_ok=True)
        result = plan(a, observed="working", session=session, receipt_exists=True, lint=([], summary))
        self.assertEqual(result, ClosePlan((
            CloseStep("finished"), CloseStep("receipt_received"),
            CloseStep("receipt_validated", summary=summary), CloseStep("accepted"),
        )))
        self.assertEqual(a, before)

    def test_idle_evidence_requires_the_initial_grace(self):
        a = assignment()
        session = {"id": "abcd1234", "name": a.title, "cwd": "/kit", "kind": "background",
                   "state": "working", "status": "idle"}
        self.assertEqual(plan(a, session=session, now=AT + datetime.timedelta(seconds=59)),
                         ClosePlan(refusal="session idle within the launch grace"))
        self.assertEqual(plan(a, session=session, now=AT + datetime.timedelta(seconds=60)),
                         ClosePlan((CloseStep("finished"),)))

    def test_partial_evidence_plans_only_the_known_prefix(self):
        a = assignment("finished")
        self.assertEqual(plan(a), ClosePlan())
        self.assertEqual(plan(a, receipt_exists=True), ClosePlan((CloseStep("receipt_received"),)))
        self.assertEqual(plan(a, receipt_exists=False), ClosePlan((CloseStep("receipt_missing"),)))

    def test_lint_errors_do_not_publish_a_summary(self):
        summary = ReceiptSummary("done", verdict="FAIL")
        result = plan(assignment("receipt_received"), lint=(["first error", "second error"], summary))
        self.assertEqual(result, ClosePlan((CloseStep("receipt_invalid", "first error"),)))

    def test_validated_node_requires_a_summary(self):
        a = assignment("receipt_validated")
        self.assertEqual(plan(a), ClosePlan(refusal="nn=1 is receipt_validated without a receipt_summary"))
        a.receipt_summary = ReceiptSummary("needs_input")
        self.assertEqual(plan(a), ClosePlan((CloseStep("closed_needs_input"),)))

    def test_terminal_state_needs_no_evidence(self):
        self.assertEqual(plan(assignment("accepted")), ClosePlan())
