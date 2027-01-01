"""本轮的工具回执。调用成功、业务终态、用户要求分别核对。"""

from __future__ import annotations

import hashlib
import json
import os
import threading
from dataclasses import dataclass

_CORE = "plugin:system-core"
_FILE = {"write", "edit", "multi_edit"}


def _digest(value):
    return hashlib.blake2s(value.encode("utf-8", "surrogatepass"), digest_size=16).digest()


def _identity(source, name, args):
    # 只比较同一轮中同源同参的未决操作。展示描述不是业务参数。
    values = dict(args)
    if source == _CORE:
        values.pop("description", None)
        if name in _FILE:
            values["path"] = os.path.normpath(str(values.get("path", "")))
    return source, name, _digest(json.dumps(values, sort_keys=True, ensure_ascii=False, default=str))


def delivery_state(data):
    """可选插件契约。禁止从日志、自然语言或模型填写的工具参数推断业务状态。"""
    if not isinstance(data, dict) or "delivery" not in data:
        return None
    item = data["delivery"]
    if isinstance(item, dict):
        key, state = item.get("id"), item.get("state")
        if (
            isinstance(key, str)
            and 0 < len(key) <= 128
            and key.strip()
            and state in ("complete", "pending", "failed", "partial")
        ):
            return _digest(key), state
    return b"", "invalid"


@dataclass(frozen=True)
class Receipt:
    target: tuple
    state: str
    action: tuple
    # None 只能按原命令匹配。空集表示摘要存在跳过等情况，不足以核销之前的失败。
    coverage: frozenset[bytes] | None = None

    def covers(self, prior: Receipt) -> bool:
        if self.coverage is None:
            return self.target == prior.target
        return prior.coverage is not None and bool(prior.coverage) and prior.coverage <= self.coverage


def _failed_read_only_script(entry, result):
    # 显式失败的只读探查仍记入执行历史，但不能据此认定有未完成的写入或交付。
    from ..toolkit.registry import ToolRegistry

    data = getattr(result, "data", None)
    if result.success is not False or not isinstance(data, dict) or data.get("result_budget_exhausted"):
        return False
    tools = data.get("child_tools")
    reads = (getattr(entry, "metadata", None) or {}).get("nested_tools")
    if not isinstance(tools, dict) or not tools or not isinstance(reads, dict):
        return False
    calls = failures = 0
    for name, row in tools.items():
        if reads.get(name) != _CORE or not isinstance(row, dict):
            return False
        child = ToolRegistry.get_instance().get(name)
        if not child or child.source != _CORE or child.danger != "safe":
            return False
        n, failed = row.get("calls"), row.get("failures")
        if type(n) is not int or type(failed) is not int or not 0 <= failed <= n or not n:
            return False
        calls += n
        failures += failed
    return calls == data.get("child_calls") and failures == data.get("child_failures")


def _test_receipt(action, command, workdir, data):
    from .capability_acceptance import retest_scope

    state = data["test_summary"]
    if type(data.get("exit_code")) is not int or data["exit_code"] != 0 or state == "failed":
        state = "test_failed"
    elif state == "passed":
        state = "complete"
    elif state != "empty":
        state = "unknown"
    # 超时和说明属于调用设置。显式目标另存摘要，不保存命令或用户参数。
    target = (_CORE, "test", _digest(workdir), _digest(command) if command else action[-1])
    coverage = None
    if scope := retest_scope(command, data, passed=state == "complete"):
        launch, tests = scope
        prefix = json.dumps([workdir, launch])
        coverage = frozenset(_digest(prefix + test) for test in tests)
    return Receipt(target, state, action, coverage)


def _receipt(source, name, args, data, workdir):
    if not isinstance(data, dict) or not (
        "delivery" in data
        or (source == _CORE and ("write_verified" in data or "test_summary" in data))
        or (source == "plugin:system-ptc" and name == "programmatic")
    ):
        return None
    action = _identity(source, name, args)
    if source == _CORE and name in _FILE and "write_verified" in data:
        matched = data["write_verified"]
        path = os.path.abspath(os.path.join(workdir, str(args.get("path", ""))))
        state = "complete" if matched is True else "mismatch" if matched is False else "unchecked"
        return Receipt((source, "file", _digest(os.path.normcase(path))), state, action)
    if source == _CORE and name == "bash" and "test_summary" in data:
        from .capability_acceptance import is_test_inspection

        command = str(args.get("command") or "")
        if not is_test_inspection(command):
            return _test_receipt(action, command, workdir, data)
        return None
    if source == "plugin:system-ptc" and name == "programmatic":
        if data.get("child_failures") or data.get("result_budget_exhausted"):
            # 子调用统计描述一次尝试，不代表用户要求的最终状态。仍保留核查和防重依据。
            return Receipt((source, "attempt", action[-1]), "partial", action)
    if source.startswith("plugin:") and (delivery := delivery_state(data)):
        key, state = delivery
        return Receipt((source, "job", key) if key else (source, "invalid", action), state, action)
    return None


class TurnEvidence:
    """工具线程只提交小回执，worker 按已配对的返回串行消费。无历史读写。"""

    def __init__(self, *, requested_tests=False):
        self.requested_tests = requested_tests
        self.test_seen = False
        self._lock = threading.Lock()
        self._received = {}
        self.open: dict[tuple, Receipt] = {}
        self._blocked = set()

    def blocked(self, source, name, args, call_id=None):
        return bool(self._blocked and _identity(source, name, args) in self._blocked)

    def capture(self, call_id, entry, args, result, workdir):
        if not isinstance(call_id, str) or not call_id:
            return
        if (
            entry.source == "plugin:system-ptc"
            and entry.name == "programmatic"
            and _failed_read_only_script(entry, result)
        ):
            return
        guard = getattr(result, "_delivery_guard", None)
        if guard and "delivery_guard" in entry.metadata:
            identity, state, _ = guard
            action = _identity(entry.source, entry.name, args)
            kind = "conflict" if state == "conflict" else "operation"
            if state == "pending" and "verify" in entry.metadata["delivery_guard"]:
                state = "verify"
            receipt = Receipt((entry.source, kind, identity), state, action)
        else:
            receipt = _receipt(entry.source or "", entry.name, args, getattr(result, "data", None), str(workdir))
            if receipt is None and self.requested_tests and entry.name == "bash" and result.success is False:
                from .capability_acceptance import is_test_command, is_test_inspection

                command = args.get("command")
                if isinstance(command, str) and is_test_command(command) and not is_test_inspection(command):
                    # 有调用来源及工作目录时，非结构化失败也可由后续同范围的真实测试核销。
                    action = _identity(entry.source or "", entry.name, args)
                    receipt = _test_receipt(action, command, str(workdir), {"exit_code": 1, "test_summary": "failed"})
        if receipt:
            with self._lock:
                if len(self._received) < 128 and call_id not in self._received:
                    self._received[call_id] = receipt
                else:
                    self._received.pop(call_id, None)

    def observe(self, results):
        from ..toolkit.tool_name_mapper import ToolNameMapper

        with self._lock:
            received, self._received = self._received, {}
        # 同一并发批次无先后保证。成功只能核销批次开始前的旧失败。
        previous_tests = [r for r in self.open.values() if r.target[1] == "test"]
        changed = self.requested_tests and any(
            isinstance(item, dict) and item.get("tool_call_id") and item.get("success") is True
            and ToolNameMapper.to_native(item.get("name") or "") in _FILE
            for item in results
        )
        if changed:
            # 与写入同批的测试没有可证明的先后关系；旧版本通过不能代替复测。
            self.test_seen = False
        for item in results:
            if not isinstance(item, dict) or not item.get("tool_call_id"):
                continue
            name = ToolNameMapper.to_native(item.get("name") or "")
            receipt = received.pop(item["tool_call_id"], None)
            success = item.get("success") is True
            # 插件或适配器可能只返回调用状态，而没有结构化测试回执。仅在
            # 用户明确要求测试且命令可识别时记录；成功的普通 shell 命令不能核销。
            if self.requested_tests and name == "bash" and receipt is None:
                from .capability_acceptance import is_test_command, is_test_inspection

                args = item.get("arguments")
                command = args.get("command") if isinstance(args, dict) else None
                if not success and isinstance(command, str) and is_test_command(command) and not is_test_inspection(command):
                    action = _identity("untyped", name, {"command": command})
                    target = ("untyped", "test", action[-1])
                    receipt = Receipt(target, "test_failed", action)
                # 未提供可信的测试摘要：成功调用只能证明命令返回，不能证明测试通过。
                # 不挂起新的回执，后续实际测试仍可为本轮提供通过证据。
            if receipt and receipt.action[1] == name:
                state = receipt.state
                prior = self.open.get(receipt.target)
                if state == "complete" and success:
                    if receipt.target[1] == "test":
                        if changed:
                            continue
                        self.test_seen = True
                        for old in previous_tests:
                            if self.open.get(old.target) is old and receipt.covers(old):
                                self.open.pop(old.target)
                    else:
                        self.open.pop(receipt.target, None)
                elif state == "absent":
                    # 空预查既不是成功提交，也不是待结清事项。不计为待核销回执。
                    pass
                elif state != "complete":
                    if state == "pending" and prior:
                        state = "waiting"
                    if prior or len(self.open) < 64:
                        self.open[receipt.target] = Receipt(receipt.target, state, receipt.action, receipt.coverage)
                    if (
                        len(self._blocked) < 128
                        and (
                            receipt.target[1] != "operation"
                            or state != "invalid"
                            or (prior and prior.state == "invalid")
                        )
                        and state
                        in (
                            "mismatch",
                            "unchecked",
                            "pending",
                            "waiting",
                            "partial",
                            "invalid",
                        )
                    ):
                        self._blocked.add(receipt.action)

    def outcome_states(self):
        # 尝试记录供防重逻辑使用，不能独立证明用户的交付目标失败。
        return list(dict.fromkeys(r.state for r in self.open.values() if r.target[1] != "attempt"))
