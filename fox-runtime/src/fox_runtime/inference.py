"""宿主提供受约束的任务事实、回执和发送副本。运行时只接触类别、摘要和选择结果。"""

from __future__ import annotations

import ast
import os
import re
from threading import RLock

import hashlib
import json


def fingerprint(value):
    raw = (
        value
        if isinstance(value, str)
        else json.dumps(value, sort_keys=True, default=str, ensure_ascii=False, separators=(",", ":"))
    )
    return hashlib.blake2s(raw.encode("utf-8", "replace"), digest_size=16).hexdigest()


_PATH = r"((?:[\w-][\w.-]*/)*[\w-][\w.-]*\.[A-Za-z0-9]{1,10})"
_WRITE = re.compile(
    r"(?:写入|保存到|写到|另存为|修复|修正|修改|更新|创建|新建|\b(?:edit|fix|update|write to|save to|create)\s+)\s*\x60?"
    + _PATH
    + r"(?=[，。；,;\x60\s]|中|的|里|$)",
    re.I | re.ASCII,
)
_CHANGE = re.compile(
    r"(?:把|将)\s*\x60?" + _PATH + r"\x60?\s*(?:的|中|里)[^。，,\n]{1,70}(?:改为|改成|替换为)", re.ASCII
)
_TEST = re.compile(
    r"(?:运行|执行|跑|通过|重跑|复跑)\s*(?:相关|所有|全部|单元|回归|这些|一次)*\s*(?:测试|单测|pytest|用例)|"
    r"\b(?:run|rerun)\s+(?:the\s+)?(?:pytest|tests?|unit tests?)\b",
    re.I,
)
_INTEGER = re.compile(
    r"(?:只|仅)(?:回复|输出|返回|回答)[^。，,；;\n]{0,20}整数[。!！\s]*$|\bonly (?:an? )?integer[.! ]*$", re.I
)
_BARE_CLAIM = re.compile(
    r"(?:(?:任务)?已(?:全部)?(?:完成|修改|修复|写入|通过)|测试(?:已)?(?:全部)?通过|"
    r"OK|completed|fixed|all tests passed|done)[。.!！]?",
    re.I,
)
_CAUTION = re.compile(
    r"未(?:完成|运行|执行|通过|验证|能|写入|修改)|无法|失败|不能|尚未|缺少|没有|"
    r"\b(?:not|unable|failed|cannot|couldn.t|unverified)\b",
    re.I,
)
_HEADER = re.compile(r"^#File: ([^\n]+?)#[0-9a-f]+ (\[ref=R[0-9a-f]+\]) \(Lines 1-\d+ of \d+\) has_more=false\n")
_REJECT = re.compile(
    r"^\s*(?:上次|刚才|上一轮|前一次|你的上个)(?:的|你|那个|给的|提交的)*"
    r"(?:改动|修改|结果|答案|实现|修复|代码)(?:还是|仍然|仍|是|有|完全)*(?:错了|错误|有误|不对|没生效|没有生效|不正确|失败)"
)
_KEEP_RETURN = re.compile(
    r"返回[^。；，\n]{0,20}(?:原有|原来|之前|现有)[^。；，\n]{0,12}值|"
    r"(?:保持|保留)[^。；，\n]{0,20}(?:返回值|分支值)|"
    r"\b(?:keep|preserve|retain) (?:the )?(?:original |existing )?(?:\w+ )?return value\b",
    re.I,
)
_HINTS = {
    "unchanged": "这次替换没有改变文件。若目标值已经满足要求，不必重复提交该替换。",
    "invariant": "请依据原始分支的条件和返回值纠正替换，保留用户指定的原值。",
    "ambiguous": "原文不唯一。请以最近读取中相邻的原文扩大匹配范围，不要原样重复。",
    "snapshot": "请先核对该文件的最新读取快照，再用当前原文请求修改。",
    "path": "请核对用户提供的路径或已读索引，不要猜测文件名。",
    "arguments": "按工具定义补齐必填字段，不重复提交相同参数。",
}
_WRITES = {"edit", "write", "multi_edit"}


def _key(path):
    return fingerprint(os.path.normcase(os.path.normpath(path)))


def _constant_branches(payload):
    """仅分析原始 AST 的简单常量分支，完全不运行用户代码。"""
    tree = ast.parse(payload.decode("utf-8-sig"))
    result = {}

    def walk(body, parent):
        for node in body:
            if isinstance(node, ast.ClassDef):
                walk(node.body, (*parent, node.name))
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if len(node.body) != 1 or not isinstance(node.body[0], ast.Return):
                continue
            expr = node.body[0].value
            if not isinstance(expr, ast.IfExp) or not isinstance(expr.test, ast.Compare):
                continue
            cond = expr.test
            if len(cond.ops) != 1 or not isinstance(cond.left, ast.Name):
                continue
            op = cond.ops[0]
            if not isinstance(op, (ast.Gt, ast.GtE, ast.Lt, ast.LtE)):
                continue
            key = (*parent, node.name, cond.left.id, isinstance(op, (ast.Gt, ast.GtE)))
            returns = (expr.body, expr.orelse)
            if all(isinstance(item, ast.Constant) and type(item.value) in (str, int, float, bool) for item in returns):
                result[key] = tuple(ast.dump(item) for item in returns)

    walk(tree.body, ())
    return result


def _classify(message):
    if "无有效修改" in message:
        return "unchanged"
    if "原始返回值约束" in message:
        return "invariant"
    if re.search(r"多处|不唯一|多个匹配|multiple (?:matches|occurrences)|not unique", message, re.I):
        return "ambiguous"
    if re.search(r"快照|引用已过期|未匹配|未找到原文|先 read|oldstring not found|stale", message, re.I):
        return "snapshot"
    if "File not found:" in message:
        return "path"
    if "Missing required arguments" in message:
        return "arguments"
    return ""


def _signature(name, args):
    return fingerprint([name, {k: v for k, v in args.items() if k != "description"}])


class Strategy:
    def __init__(self, audit, reads=None):
        self.reads = reads
        self.audit = audit
        self.short = False
        self.keep_return = False
        self.lock = RLock()
        self.memo = {}
        self.batches: dict[str, tuple[str, ...]] = {}
        self.initialized = False
        self.active = True

    def record_parallel(self, calls):
        """只记同一模型响应里的调用顺序。界面和存储仍保留逐项消息。"""
        if not self.active or not calls or len(calls) < 2:
            return
        ids: tuple = tuple(c.get("id") for c in calls.values() if isinstance(c, dict))
        if len(ids) == len(calls) and all(isinstance(k, str) and k for k in ids) and len(set(ids)) == len(ids):
            self.batches[ids[0]] = ids
            return ids

    def record_response(self, sequence, calls):
        """在响应落库前固定发送决策。调用 ID 只在本次响应内可信。"""
        if not self.active:
            return
        ids = self.record_parallel(calls)
        for msg in sequence:
            if msg.get("role") != "tool":
                continue
            cid = msg.get("tool_call_id")
            if ids and ids[0] == cid:
                msg["_parallel_ids"] = list(ids)
            if choice := _decision(self.audit, msg):
                msg["_tool_projection"] = choice

    def restore_batches(self, messages):
        for msg in messages:
            ids = msg.get("_parallel_ids")
            if (
                msg.get("role") == "tool"
                and isinstance(ids, list)
                and len(ids) >= 2
                and ids[0] == msg.get("tool_call_id")
                and all(isinstance(cid, str) and cid for cid in ids)
                and len(set(ids)) == len(ids)
            ):
                self.batches[ids[0]] = tuple(ids)

    def request_messages(self, messages):
        """在 Chat 发送副本还原原始的多调用消息。同批工具共享一次完整推理。"""
        if not self.active or not self.batches or not messages:
            return messages
        # 重复 ID、裁剪、用户插话或中间有正文时不能推断配对关系。
        positions = {}
        for i, msg in enumerate(messages):
            if msg.get("role") == "tool" and isinstance(cid := msg.get("tool_call_id"), str):
                positions[cid] = i if cid not in positions else -1
        groups = {}
        for ids in self.batches.values():
            start = positions.get(ids[0], -1) - 1
            if start < 0 or any(positions.get(cid) != start + 2 * j + 1 for j, cid in enumerate(ids)):
                continue
            first = messages[start]
            reasoning = first.get("reasoning_content")
            if not isinstance(reasoning, str) or not reasoning:
                continue
            calls = []
            for j, cid in enumerate(ids):
                item = messages[start + 2 * j]
                tools = item.get("tool_calls")
                if (
                    item.get("role") != "assistant"
                    or item.keys() - {"role", "tool_calls", "reasoning_content", "content"}
                    or (j and item.get("content"))
                    or item.get("reasoning_content") != reasoning
                    or not isinstance(tools, list)
                    or len(tools) != 1
                    or not isinstance(tools[0], dict)
                    or tools[0].get("id") != cid
                    or tools[0].get("type") != "function"
                    or tools[0].keys() - {"id", "type", "function"}
                ):
                    break
                calls.append(tools[0])
            else:
                groups[start] = calls
        if not groups:
            return messages
        out = []
        cursor = 0
        for start, calls in sorted(groups.items()):
            out.extend(messages[cursor:start])
            out.append(dict(messages[start], tool_calls=calls))
            cursor = start + 2 * len(calls)
            out.extend(messages[start + 1 : cursor : 2])
        out.extend(messages[cursor:])
        return out

    def begin(self, request, *, eligible):
        explicit_reads = self.reads

        if self.initialized:
            return False
        self.initialized = True
        msg = request.last_message
        text = msg.get("content")
        if (
            msg.get("role") != "user"
            or not isinstance(text, str)
            or not text
            or len(text) > 2048
            or any(msg.get(k) for k in ("_hook_event", "_hook_injected", "_image_attachments", "_input_attachments"))
        ):
            return False
        # 阅读授权与执行授权分开判断。排除条件句、引用及否定语境，不能把“不要修改”变成补写指令。
        intent = re.sub(r"不要(?:改|修改|覆盖|更改)(?:输入|源文件|原文件)(?:文件)?(?=[。；，,;]|$)", "", text)
        direct = not re.search(
            r"假设|例如|举例|示例|如何|解释|计划|暂不|不要|不用|不必|不能|不准|不许|无需|不执行|禁止|请勿|"
            r"不(?:修改|更新|创建|修复|写入|运行)|别(?:改|修改|动|运行|更新|写)|是否|如果|除非|同意|确认后|"
            r"等我|只(?:需)?(?:讨论|分析|说明|模拟)|翻译|[?？“”]|\x60{3}|"
            r"\b(?:skip|don't|example|explain|without|not|never|unless|if|avoid|before|wait|simulate)\b",
            intent,
            re.I,
        )
        if _REJECT.match(text):
            self.audit.reject_previous()
        self.keep_return = bool(direct and _KEEP_RETURN.search(text))
        self.short = bool(direct and _INTEGER.search(text))
        paths = {_key(m[1]) for regex in (_WRITE, _CHANGE) for m in regex.finditer(text)} if direct else set()
        tests = bool(direct and _TEST.search(text))
        candidates = explicit_reads.compound_paths(text) if eligible else ()
        self.short &= bool(candidates or paths or tests)
        profile = ""
        if candidates:
            if target := request.read_target():
                role, root = target
                cfg = request.model
                profile = fingerprint(
                    [
                        "v1",
                        role,
                        root,
                        cfg.get("模型名称") or cfg.get("model"),
                        cfg.get("provider_id") or cfg.get("provider_name") or cfg.get("provider"),
                        cfg.get("config_id"),
                        len(candidates),
                        sorted(os.path.splitext(p)[1].lower() for p in candidates),
                        len(paths),
                        tests,
                        self.short,
                    ]
                )
        return self.audit.plan(profile, len(candidates) if profile else 0, paths, tests)

    def fallback(self):
        self.audit.fast = False
        self.audit.profile = ""

    def invalidate(self):
        self.active = False
        self.audit.interrupted = True
        with self.lock:
            self.memo.clear()

    def needs_check(self):
        return self.active and (self.short or bool(self.audit.gaps()))

    def check(self, answer):
        if not self.active:
            return answer
        value = answer.strip()
        correct = not self.short or bool(re.fullmatch(r"[+-]?[0-9]+", value))
        # 未结清的回执只足以质疑整句成功确认，不能凭「已修复」等片段否定具体总结。
        # 正文中的具体承诺由交付核验处理；审计仍记录缺项，避免误计为学习成功。
        claim = bool(_BARE_CLAIM.fullmatch(value) or (self.short and not _CAUTION.search(value)))
        result = self.audit.assess(correct, claim)
        if result == "ok":
            return answer
        missing = self.audit.gaps()
        facts = []
        if "write" in missing:
            facts.append("缺少目标文件的有效写入回执")
        if "test" in missing:
            facts.append(
                "仍有早前失败的测试未确认复测通过" if self.audit.tested else "缺少最后一次修改后的成功测试回执"
            )
        if "format" in missing:
            facts.append("回复格式应为单个整数")
        note = "。".join(facts)
        return "尚未核实任务完成情况。" + note + "。"

    def cache(self, cid, key, result=None):
        with self.lock:
            if not self.active:
                return None
            if result is not None:
                if len(self.memo) >= 16:
                    self.memo.pop(next(iter(self.memo)))
                self.memo[key] = result
            elif key in self.memo:
                self.audit.reused(cid)
                return self.memo[key]
        return None

    def validate_edit(self, path, before, after):
        if not (self.active and self.keep_return and before and path.suffix in (".py", ".pyw")):
            return
        if max(len(before), len(after)) > 256 * 1024:
            return
        try:
            old, new = _constant_branches(before), _constant_branches(after)
        except SyntaxError, UnicodeError, RecursionError, ValueError:
            return
        changed = [key for key in old.keys() & new.keys() if old[key] != new[key]]
        if len(changed) != 1:
            return
        key = changed[0]
        if len(set(old[key])) == 2 and not self.audit.preserve_return(
            any(a == b for a, b in zip(old[key], new[key], strict=True))
        ):
            raise ValueError("原始返回值约束未满足。两个返回分支都发生了变化，未写入文件。")

    def correction_allowed(self, name, args, entry):
        if not self.active or not self.audit.corrected:
            return True
        if not entry or entry.source != "plugin:system-core" or entry.metadata.get("_plugin_root_kind") != "system":
            return False
        if name in _WRITES and isinstance(args.get("path"), str):
            return self.audit.allow_correction("write", _key(args["path"]))
        if name == "bash":
            explicit_reads = self.reads

            return self.audit.allow_correction("test") and explicit_reads.test_invocation(args)
        return name in {"read", "grep", "glob", "list"} and entry.danger == "safe"

    def guard(self, name, args):
        if not self.active or name not in _WRITES or not isinstance(args.get("path"), str):
            return True
        return not self.audit.repeat_failed(_key(args["path"]), _signature(name, args))

    def capture(self, cid, name, args, result):
        if not self.active:
            return
        data = getattr(result, "data", None)
        data = data if isinstance(data, dict) else {}
        ok = bool(result and result.success)
        failure = _classify(str(result)[:1000]) if not ok else ""
        kind, verified = "other", None
        target = _key(str(args.get("path") or ""))
        if name == "read":
            kind = "read"
            if ok:
                with self.audit.lock:
                    self.audit.errors.pop(target, None)
        elif name in _WRITES:
            kind, verified = "write", data.get("write_verified")
            # 原生编辑器会在匹配前拒绝等值替换。这类失败既不提供写入证据，也不撤销其他替换的回执。
            old = args.get("oldString", args.get("old_string"))
            if (
                name == "edit"
                and not ok
                and isinstance(old, str)
                and old
                and old == args.get("newString", args.get("new_string"))
                and str(getattr(result, "error", "")).startswith("#1: 需要非空 oldString 和不同的 newString")
            ):
                failure = "unchanged"
            if failure == "unchanged":
                kind = "noop"
            with self.lock:
                self.memo.clear()
        elif name == "bash" and "test_summary" in data:
            kind = "test"
            target = fingerprint(str(args.get("command") or ""))
            verified = (
                data["test_summary"] == "passed" and type(data.get("exit_code")) is int and data["exit_code"] == 0
            )
        self.audit.observe(cid, kind, target, _signature(name, args) if failure else "", ok, verified, failure)


def _decision(audit, msg):
    cid = msg.get("tool_call_id")
    text = msg.get("content")
    if not isinstance(text, str) or cid not in getattr(audit, "facts", {}) or audit.interrupted:
        return None
    kind, target, ok, *_ = audit.facts[cid]
    mode = audit.transform(cid, compact=True)
    if kind == "read" and ok:
        mode = mode or "read"
    if mode not in ("read", "file", "receipt") and mode not in _HINTS:
        return None
    return [mode, target if kind == "read" else "", fingerprint(text)]


def project(audit, messages):
    """生产请求只使用原响应定稿的类别，禁止按本轮同名调用改写历史。"""
    out = None
    seen = set()
    for i, msg in enumerate(messages):
        if msg.get("role") != "tool":
            if msg.get("role") == "user" and not msg.get("_hook_event"):
                seen.clear()
            continue
        choice = msg.get("_tool_projection") or (audit and _decision(audit, msg))
        if not isinstance(choice, list) or len(choice) != 3 or not all(isinstance(v, str) for v in choice):
            continue
        mode, target, digest = choice
        text = msg.get("content")
        if (
            not isinstance(text, str)
            or "[已遮蔽]" in text
            or "<persisted-output>" in text
            or fingerprint(text) != digest
        ):
            continue
        if mode in ("read", "file"):
            key = (target, text)
            if target and len(text) > 128 and key in seen:
                mode = "reuse"
            seen.add(key)
        elif mode not in _HINTS and mode != "receipt":
            continue
        new = text
        if mode == "reuse":
            new = "同一文件内容与上方完全相同。"
        elif mode == "file":
            new = _HEADER.sub(r"\1 \2\n", text, count=1)
        elif mode == "receipt" and "\n" not in text and text.endswith("（回读字节一致，无需重复 read）"):
            new = text.removesuffix("（回读字节一致，无需重复 read）") + " [verified]"
        elif mode in _HINTS and _HINTS[mode] not in text:
            new += "\n" + _HINTS[mode]
        if new != text:
            if out is None:
                out = list(messages)
            out[i] = dict(msg, content=new)
    return out if out is not None else messages


class InferencePolicy:
    """Fox 会话专属的预读、停滞检测和交付检查。"""

    strategy = None

    def prepare(self, request, messages):
        self.redirect = False
        if request.repeated >= 3:
            decision = request.decision()
            if decision == "stop":
                raise RuntimeError("[loop_stalled] 循环策略已停止重复工具调用")
            if decision in ("warn", "redirect"):
                self.redirect = decision == "redirect"
                from loguru import logger

                logger.warning(f"[LoopPolicy] 连续 {request.repeated} 轮工具调用和结果相同")

        eligible = not request.isolated and request.round_count == 1 and request.window >= 16384
        if eligible and request.prefetch():
            eligible = False
        if self.strategy is None and hasattr(request.audit, "plan") and not request.isolated:
            self.strategy = Strategy(request.audit, request.reads)
            self.strategy.restore_batches(messages)
            if self.strategy.begin(request, eligible=eligible) and eligible and not request.prefetch(compound=True):
                self.strategy.fallback()
        self.held = bool((self.strategy and self.strategy.needs_check()) or request.needs_review)
        return self.held

    def finish(self, feedback, messages, answer, calls):
        if calls and feedback.repair:
            return feedback.repair, [], {}
        if self.held and not calls and feedback.can_verify:
            draft = answer
            answer = feedback.verify(draft)
            if self.strategy and answer is not None and answer == draft:
                answer = self.strategy.check(answer)
            if answer is None:
                return None
        extra = {}
        if self.redirect:
            previous = next((msg["tool_calls"] for msg in reversed(messages) if msg.get("tool_calls")), [])
            extra = dict(
                redirect=True,
                previous_calls=[
                    (
                        tc["function"]["name"],
                        feedback.parse(tc["function"]["arguments"], tc["function"]["name"]),
                    )
                    for tc in previous
                ]
                if calls
                else [],
            )

        return answer, calls, extra
