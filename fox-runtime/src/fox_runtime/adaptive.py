"""Bounded local policy feedback. No transcript, executable code or credentials in the policy store."""

from __future__ import annotations

import sqlite3
import time
from statistics import median
from uuid import uuid4

from .governance import BoundAudit, reference


def select_plan(history):
    """Prefer verified outcomes, then wall time, requests and tokens. Occasionally retest."""
    if not history:
        return True, "cold"
    if not history[0][1]:
        return not history[0][0], "recover"
    # The journal has a rolling retention cap. Its length can stop advancing.
    if len(history) == 3 or (len(history) >= 7 and all(r[0] == history[0][0] for r in history[:7])):
        return not history[0][0], "compare"

    window = history[:24]
    metered = all(row[3] for row in window if row[1])

    arms = [[row for row in window if bool(row[0]) == arm] for arm in (False, True)]
    if not all(arms):
        return bool(history[0][0]), "retain"
    successes = [[r for r in arm if r[1]] for arm in arms]
    times = [[r[4] for r in passed] for passed in successes]
    # A single timing inside the other plan's observed range is inconclusive.
    # Prefer fewer round trips in that case. Verification always ranks first.
    overlap = min(map(len, times)) == 1 and max(map(min, times)) <= min(map(max, times))

    def score(index):
        passed = successes[index]
        if not passed:
            return (0.0, 0, 0, 0)
        rate = len(passed) / len(arms[index])
        elapsed = -median(times[index])
        requests = -median(r[2] for r in passed)
        tokens = -median(r[3] for r in passed) if metered else 0
        if overlap:
            return rate, requests, tokens, elapsed
        return rate, elapsed, requests, tokens

    return score(1) >= score(0), "measured"


class AdaptiveAudit(BoundAudit):
    """Run-local decision state. The host supplies only derived facts and opaque references."""

    def __init__(self, session_id, turn_id="", parent="", journal=None):
        super().__init__(session_id, turn_id, parent)
        self.journal = journal
        self.profile = ""
        self.fast = False
        self.required = set()
        self.writes = {}
        self.tests = False
        self.tested = False
        self.failed_tests = set()
        self.errors = {}
        self.facts = {}
        self.corrected = False
        self.refused = False
        self.format_ok = True
        self.attempted = False
        self.interrupted = False
        self.total_usage = 0
        self.receipts = 0
        self.sends = 0
        self.committed = set()
        self.projected = set()

    def decide(self, cid, name, target, state, *, deadline=None):
        if state != "approved":
            self.refused = True
        super().decide(cid, name, target, state, deadline=deadline)

    def reject_previous(self):
        if self.journal and self.parent:
            try:
                if self.journal.reject(self.session, self.parent):
                    self._event("feedback_rejected", previous=self.parent)
            except sqlite3.Error:
                self._event("learning_unavailable")

    def preserve_return(self, consistent):
        with self.lock:
            self._event("constraint_checked", rule="original_branch", satisfied=consistent)
        return consistent

    def plan(self, profile, candidates, required, tests):
        self.required = set(required)
        self.tests = tests
        if not candidates:
            return False
        self.profile = profile
        samples = []
        if self.journal:
            try:
                samples = self.journal.experience(profile)
            except sqlite3.Error:
                self._event("learning_unavailable")
        self.fast, basis = select_plan(samples)
        self._event("strategy", accelerated=self.fast, basis=basis, samples=len(samples), inputs=candidates)
        return self.fast

    def usage(self, fields):
        super().usage(fields)
        for key in ("prompt_tokens", "completion_tokens"):
            if type(fields.get(key)) is int:
                self.total_usage += fields[key]

    def project(self, stage, *args, **kwargs):
        if stage == "send":
            self.sends += 1
        return super().project(stage, *args, **kwargs)

    def reused(self, cid):
        with self.lock:
            self._event("read_reused", call=reference(cid))

    def observe(self, cid, kind, target, signature, success, verification, failure):
        with self.lock:
            if self.closed:
                return
            self.attempted = True
            if kind == "write":
                if success:
                    self.tested = False
                    self.committed.add(target)
                    self.errors.pop(target, None)
                self.writes[target] = success and verification is True
            elif kind == "test":
                if success and verification is True:
                    self.failed_tests.discard(target)
                    self.tested = True
                else:
                    self.failed_tests.add(target)
            if failure:
                if kind == "write":
                    self.errors[target] = signature
                self._event("tool_correction", call=reference(cid), reason=failure)
            self.facts[cid] = (kind, target, success, verification, failure)
            if verification is True:
                self.receipts += 1
            if kind in ("write", "test"):
                self._event(
                    "verification", call=reference(cid), category=kind, verified=verification is True and success
                )

    def allow_correction(self, kind, target=""):
        """Corrections may fill gaps but never repeat committed effects or acquire new authority."""
        with self.lock:
            if self.interrupted or not self.corrected:
                return True
            if self.refused:
                return False
            if kind == "read":
                return True
            if kind == "test":
                return self.tests and not self.tested and not self.failed_tests
            if kind == "write":
                return target in self.required and target not in self.committed
            return False

    def repeat_failed(self, target, signature):
        with self.lock:
            if self.errors.get(target) == signature:
                self._event("failed_replay_blocked", target=target)
                return True
            return False

    def transform(self, cid, *, duplicate=False, compact=False):
        """Decide on a transient projection. Host controls eligible tool fields."""
        info = self.facts.get(cid)
        if not info or self.interrupted:
            return ""
        kind, _, ok, verified, failure = info
        choice = ""
        if failure:
            choice = failure
        elif ok and kind == "read" and duplicate:
            choice = "reuse"
        elif ok and compact and self.fast and kind == "read":
            choice = "file"
        elif ok and compact and self.fast and kind == "write" and verified is True:
            choice = "receipt"
        if choice and (cid, choice) not in self.projected:
            self.projected.add((cid, choice))
            self._event("selection", call=reference(cid), action=choice)
        return choice

    def gaps(self):
        missing = []
        if any(not self.writes.get(k) for k in self.required) or False in self.writes.values():
            missing.append("write")
        if self.failed_tests or (self.tests and not self.tested):
            missing.append("test")
        if not self.format_ok:
            missing.append("format")
        return missing

    def assess(self, format_ok, claimed):
        self.format_ok = format_ok
        missing = self.gaps()
        self._event("acceptance", missing=missing, verified=self.receipts)
        if missing and claimed and not self.interrupted:
            if not self.corrected and not self.refused:
                self.corrected = True
                self._event("correction_requested", reasons=missing)
                return "retry"
            return "unverified"
        return "ok"

    def finish(self, status):
        with self.lock:
            self._event("outcome", missing=self.gaps(), verified=self.receipts, status=status)
            if (
                self.profile
                and self.attempted
                and self.sends
                and not self.interrupted
                and not self.refused
                and status == "completed"
                and (self.required or self.tests or self.writes)
            ):
                passed = not self.gaps() and self.receipts > 0
                self._event(
                    "learning",
                    profile=self.profile,
                    fast=self.fast,
                    passed=passed,
                    basis="host_receipts",
                    sends=self.sends,
                    tokens=self.total_usage,
                    elapsed_ms=(time.monotonic_ns() - self.start) // 1_000_000,
                )
            super().finish(status)


class DelegatedLease:
    """A fresh capability domain per child. A parent approval never authorizes a child."""

    def __init__(self, session, task, role, allowed):
        self.identity = (session, task, role)
        self.allowed = frozenset(allowed)
        self.used = set()
        self.pending = set()
        self.closed = False
        self._reset()

    def _reset(self, parent=""):
        session, task, role = self.identity
        self.pending.clear()
        self.audit = BoundAudit(session, task, parent)
        self.audit.agent_id = reference(role)
        self.audit.run_id = uuid4().hex

    def bind(self, session, task):
        if self.identity[:2] != (session, task) or self.closed:
            raise PermissionError("Invalid delegation")
        if self.audit.closed:
            self._reset(self.audit.run_id)
        return self.audit

    def begin(self, identity, cid, name, scope):
        if self.audit.closed or self.identity != identity or name not in self.allowed or not cid or cid in self.used:
            return False
        self.used.add(cid)
        self.pending.add(cid)
        self.audit.request(cid, name, scope)
        return True

    def deny(self, cid, name, scope, state="denied"):
        if cid in self.pending:
            self.pending.remove(cid)
            self.audit.decide(cid, name, scope, state)

    def approve(self, identity, cid, name, original, current):
        if self.identity != identity or name not in self.allowed or current != original or self.audit.closed:
            return None
        action = self.audit.actions.get(cid)
        if not action or action.metadata["target"] != original or action.value != name:
            return None
        if cid not in self.pending:
            return None
        self.pending.remove(cid)
        self.audit.decide(cid, name, original, "approved")
        return self.audit.consume(cid, name, current)

    def close(self):
        self.closed = True
        self.pending.clear()
        if not self.audit.closed:
            self.audit.finish("closed")
