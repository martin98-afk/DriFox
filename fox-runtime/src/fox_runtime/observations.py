"""One read-only view per service generation. No audit, messages or tool values escape."""

from collections import OrderedDict, deque
from threading import RLock
from uuid import uuid4
from weakref import WeakValueDictionary

from .governance import reference
from .hooks import HookEventName


_instances = WeakValueDictionary()
_lock = RLock()
SECTIONS = ("summary", "lineage", "context", "permissions", "evidence", "strategy", "hooks")
NATIVE = ("run_start", "before_model", "after_model", "run_end", "run_error")
BRIDGED = (
    "run_cancelled",
    "before_context",
    "after_context",
    "before_tool",
    "after_tool",
    "approval_requested",
    "approval_resolved",
    "delegation_start",
    "delegation_end",
)


def observe(generation, audit, child, message_turn_id=None):
    # Resolve the same service generation as the caller's capability pool, including reload trials.
    with _lock:
        views = _instances.get(generation)
    if views is not None:
        return views.attach(audit, child, message_turn_id)


class _Run:
    def __init__(self, audit, child):
        self.turn = audit.turn
        self.lock = RLock()
        self.summary = dict(run_id="", status="running", steps=0, child=child)
        self.lineage = dict(parent_run_id=audit.parent)
        self.context = dict(projections=0, sends=0, estimated_request_tokens=0, last_request_tokens=0)
        self.permissions = dict(requested=0, approved=0, denied=0, cancelled=0, consumed=0, invalid=0)
        self.evidence = dict(nodes=0, edges=0, results=0, failed=0, verified=0, missing=0)
        self.strategy = dict(accelerated=False, samples=0, reused=0, corrections=0)
        self.hooks = deque(maxlen=256)
        self.evicted_seq = 0
        self.inflight = set()
        self.writes = OrderedDict()

    def update(self, audit, event):
        kind = event["kind"]
        with self.lock:
            self.summary.update(run_id=audit.run_id, steps=audit.step, status=audit.status)
            self.evidence.update(nodes=len(audit.graph.nodes), edges=len(audit.graph.edges))
            hook = ""
            if kind == "finished":
                self.inflight.clear()
            elif kind == "runtime_hook":
                hook = event["event"]
            elif kind == "projection":
                self.context["projections"] += 1
                if event["stage"] == "send":
                    self.context["sends"] += 1
                    tokens = audit.ledgers[event["ledger"]][2].request_tokens
                    # 工具结果到达与下一次请求投影是两个事件。读者用此计数排除旧快照。
                    self.context["results_at_send"] = self.evidence["results"]
                    self.context["prior_output_tokens"] = self.context.get("output_tokens", 0)
                    self.context["last_request_tokens"] = tokens
                    self.context["estimated_request_tokens"] += tokens
            elif kind == "usage":
                usage = event["reported"]
                elapsed = usage.get("elapsed_ms", 0)
                ttft = usage.get("ttft_ms", 0)
                if ttft > 0:
                    self.context.setdefault("ttft_ms", ttft)
                prompt = usage.get("prompt_tokens")
                if type(prompt) is int and prompt > 0:
                    self.context["last_request_tokens"] = self.context["measured_input_tokens"] = prompt
                output = usage.get("completion_tokens")
                if (type(output) is not int or output <= 0) and usage.get("estimated_output", 0) > 0:
                    output = usage["estimated_output"]
                    self.context["output_is_estimate"] = True
                if isinstance(output, int) and output > 0:
                    self.context["output_tokens"] = self.context.get("output_tokens", 0) + output
                    if elapsed > ttft > 0:
                        self.context["timed_tokens"] = self.context.get("timed_tokens", 0) + output
                        self.context["generation_ms"] = self.context.get("generation_ms", 0) + elapsed - ttft
            elif kind == "verification" and event["category"] == "write":
                key = event["call"]
                # A reused tool id is ambiguous, so never present it as a verified write.
                self.writes[key] = event["verified"] if key not in self.writes else None
                if len(self.writes) > 512:
                    self.writes.popitem(last=False)
            elif kind == "permission_requested":
                self.permissions["requested"] += 1
                hook = "approval_requested"
            elif kind == "permission_resolved":
                decision = event["decision"]
                self.permissions[decision if decision in ("approved", "cancelled") else "denied"] += 1
                hook = "approval_resolved"
            elif kind == "lease_denied":
                self.permissions["invalid"] += 1
            elif kind == "lease_consumed":
                self.permissions["consumed"] += 1
                self.inflight.add(event["call"])
                hook = "before_tool"
            elif kind == "tool_result":
                self.evidence["results"] += 1
                self.evidence["failed"] += int(not event["success"])
                if event["call"] in self.inflight:
                    self.inflight.remove(event["call"])
                    hook = "after_tool"
            elif kind in ("acceptance", "outcome"):
                self.evidence.update(verified=event["verified"], missing=len(event["missing"]))
            elif kind == "strategy":
                self.strategy.update(accelerated=event["accelerated"], samples=event["samples"])
            elif kind == "read_reused":
                self.strategy["reused"] += 1
            elif kind in ("tool_correction", "correction_requested"):
                self.strategy["corrections"] += 1
            if hook in NATIVE or hook in BRIDGED:
                if len(self.hooks) == self.hooks.maxlen:
                    self.evicted_seq = self.hooks[0]["seq"]
                step = event["step"] + int(hook == "before_model")
                self.hooks.append(dict(event=hook, seq=event["seq"], step=step, us=event["us"]))

    def metrics(self):
        """One coherent snapshot with no messages, tool arguments, grants or hook payloads."""
        with self.lock:
            return dict(
                **self.summary,
                context=self.context.copy(),
                permissions=self.permissions.copy(),
                evidence=self.evidence.copy(),
                strategy=self.strategy.copy(),
            )

    def read(self, section, after, run_id):
        with self.lock:
            base = self.summary.copy()
            if section == "summary":
                return dict(
                    base,
                    consumed=self.permissions["consumed"],
                    denied=self.permissions["denied"],
                    verified=self.evidence["verified"],
                    missing=self.evidence["missing"],
                    failed=self.evidence["failed"],
                    corrections=self.strategy["corrections"],
                    sends=self.context["sends"],
                    reused=self.strategy["reused"],
                )
            if section == "hooks":
                reset = bool(run_id and run_id != base["run_id"])
                events = [row.copy() for row in self.hooks if reset or row["seq"] > after]
                return dict(base, reset=reset, truncated=self.evicted_seq > (0 if reset else after), events=events)
            return dict(base, **getattr(self, section))


class RuntimeViews:
    def __init__(self):
        self.generation = uuid4().hex
        self.runs = OrderedDict()
        self.parents = OrderedDict()
        self.lock = RLock()
        self.closed = False
        self.counts = dict(runs=0, completed=0, sends=0, denied=0, failed=0, corrections=0, reused=0, verified=0)
        with _lock:
            _instances[self.generation] = self

    def close(self):
        with _lock:
            _instances.pop(self.generation, None)
        with self.lock:
            self.closed = True
            self.runs.clear()
            self.parents.clear()

    def describe(self):
        if not self.closed:
            return dict(
                version=1,
                generation=self.generation,
                sections=list(SECTIONS),
                read_only=True,
                subscribe=True,
                receipts=True,
                totals=True,
                native_hooks=[event.value for event in HookEventName],
                engine_hooks=list(NATIVE),
                bridged_hooks=list(BRIDGED),
                bound_hooks=list(NATIVE + BRIDGED),
                hook_limit=256,
            )

    def totals(self):
        """Finished foreground runs since service load, independent of the recent session cache."""
        with self.lock:
            return None if self.closed else self.counts.copy()

    def receipts(self, session_id, call_ids):
        """Count only selected write calls in the latest main run. Never infer test coverage."""
        if not isinstance(session_id, str) or not session_id or not isinstance(call_ids, (list, tuple)):
            return None
        if not 0 < len(call_ids) <= 512 or any(not isinstance(c, str) or not 0 < len(c) <= 512 for c in call_ids):
            return None
        keys = {reference(c) for c in call_ids}
        with self.lock:
            view = self.runs.get((reference(session_id), ""))
            if view is None:
                return None
            with view.lock:
                matches = [view.writes[k] for k in keys if view.writes.get(k) is not None]
                if matches:
                    return dict(matched=len(matches), verified=sum(matches))
        return None

    def attach(self, audit, child, message_turn_id=None):
        key = (audit.session, audit.turn if child else "")
        with self.lock:
            if self.closed:
                return
            view = self.runs[key] = _Run(audit, child)
            if message_turn_id and not child:
                view.turn = reference(message_turn_id)
            self.runs.move_to_end(key)
            if len(self.runs) > 128:
                self.runs.popitem(last=False)

            def update(current, event):
                view.update(current, event)
                if event["kind"] == "finished" and not child:
                    summary = view.read("summary", 0, "")
                    with self.lock:
                        if not self.closed:
                            self.counts["runs"] += 1
                            self.counts["completed"] += int(summary["status"] == "completed")
                            for name in ("sends", "denied", "failed", "corrections", "reused", "verified"):
                                self.counts[name] += int(summary[name])
                # The child may already have finished when the parent receives the dispatch receipt.
                if event["kind"] == "subtask" and event.get("delegated"):
                    with self.lock:
                        if not self.closed:
                            self.parents[(current.session, event["ref"])] = current.run_id
                            if len(self.parents) > 128:
                                self.parents.popitem(last=False)

            audit.observer = update
            return view

    def turn(self, session_id, turn_id):
        with self.lock:
            view = self.runs.get((reference(session_id), ""))
            if view and turn_id and view.turn == reference(turn_id):
                return view.metrics()
        return None

    def reader(self, section):
        if section not in SECTIONS:
            raise ValueError(section)

        def read(session_id, *, task_id="", after=0, run_id=""):
            if not isinstance(session_id, str) or not session_id or not isinstance(task_id, str):
                return None
            if type(after) is not int or after < 0 or not isinstance(run_id, str):
                raise ValueError("Invalid cursor")
            key = (reference(session_id), reference(task_id) if task_id else "")
            with self.lock:
                view = self.runs.get(key)
                if view:
                    data = view.read(section, after, run_id)
                    if section == "lineage":
                        data["delegated_by"] = self.parents.get(key, "")
                    return data
            return None

        return read
