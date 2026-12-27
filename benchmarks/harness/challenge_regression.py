"""开放式测试设计。已知正确实现提供快照；每种故障仅改变一个行为，按可观察差异计分。"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from benchmarks.harness.challenge_mail import Entry, mail, replay
from benchmarks.harness.challenge_suite import Challenge

LIMITS = {"lease": 4, "ack": 6, "max": 2, "backoff": 2}
MAX_LOGS = 14
MAX_EVENTS = 100
MAX_LENGTH = 14
FAULTS = {
    "arrival": "误用到达顺序",
    "tie": "同刻按相反序号处理",
    "future": "消费了截止时刻以后的事件",
    "prelead": "首次任命前提前建信",
    "global": "跨团队用同一邮件号去重",
    "join": "复合主键直接冒号拼接",
    "duplicate": "重复 new 重建在途邮件",
    "revive": "重复 new 复活终态邮件",
    "owner": "错误队长也能领取",
    "early": "退避期内提前领取",
    "stale": "不校验回执凭据",
    "direct": "投递前即可确认",
    "equal": "到期瞬间仍可操作",
    "horizon": "没有推进到查询时刻",
    "observed": "超时从发现时刻起退避",
    "renew": "重复投递延长确认期限",
    "ceiling": "达到上限后仍可重试",
    "postfail": "忽略投递后的主动失败",
    "wrongclock": "投递后仍使用领取时长",
    "fresh": "交接丢失累计领取次数",
    "same": "相同队长再次任命触发回收",
    "inherit": "新队长继承未投递的租约",
    "revoke": "交接撤回已投递的邮件",
    "old": "已投递失败仍重试给前任",
    "backoff": "换人清掉等待中的退避",
    "reroute": "换人不更新等待目标",
    "dropafter": "误取消已投递邮件",
    "drophold": "无法取消领取中的邮件",
    "doneowner": "已确认邮件被换人改写",
    "endall": "解散同时取消别的团队",
    "reopen": "解散后再次任命复活团队",
    "postedend": "解散遗漏等待确认的邮件",
}
STATES = {"held", "posted"}
PENDING = STATES | {"ready"}
OPS = {"lead": 5, "new": 5, "take": 7, "put": 6, "ack": 6, "fail": 6, "drop": 5, "end": 5}


def altered(cfg, fault):
    boxes = {}
    leaders = {}
    done = set()

    def retry(row, run, t):
        if row.attempts >= cfg["max"] + int(fault == "ceiling"):
            row.finish("dead")
            return
        if not (fault == "old" and row.status == "posted"):
            row.owner = leaders[run]
        row.status, row.key, row.at = "ready", "", t + cfg["backoff"] * row.attempts

    def expire(at):
        for (r, _), value in boxes.items():
            if value.status in STATES and value.at + int(fault == "equal") <= at:
                retry(value, r, at if fault == "observed" else value.at)

    events = cfg["events"]
    if fault != "arrival":
        events = sorted(events, key=lambda item: (item[0], -item[1] if fault == "tie" else item[1]))
    for t, _, run, op, name, *extras in events:
        if t > cfg["now"] and fault != "future":
            continue
        expire(t)
        if op == "lead" and fault == "reopen":
            done.discard(run)
        if run in done:
            continue
        if op == "end":
            done.add(run)
            for (r, _), e in boxes.items():
                if r != run and fault != "endall":
                    continue
                if e.status in PENDING and not (fault == "postedend" and e.status == "posted"):
                    e.finish("cancel")
            continue
        if op == "lead":
            if leaders.get(run) == name and fault != "same":
                continue
            leaders[run] = name
            for (r, _), e in boxes.items():
                if r != run:
                    continue
                if e.status == "held" and fault == "inherit":
                    e.owner = name
                elif e.status == "held" or (e.status == "posted" and fault == "revoke"):
                    if fault == "fresh":
                        e.attempts = 0
                    retry(e, run, t)
                elif e.status == "ready":
                    if fault == "backoff" and e.at > t:
                        e.at = t
                    if fault != "reroute":
                        e.owner = name
                elif e.status == "done" and fault == "doneowner":
                    e.owner = name
            continue
        if run not in leaders and not (fault == "prelead" and op == "new"):
            continue
        key = (run, name)
        e = boxes.get(key)
        if op == "new":
            if fault == "global" and any(n == name for _, n in boxes):
                continue
            if fault == "join" and any(":".join(pair) == ":".join(key) for pair in boxes):
                continue
            if (
                not e
                or (e.status in PENDING and fault == "duplicate")
                or (e.status not in PENDING and fault == "revive")
            ):
                boxes[key] = Entry(leaders.get(run, ""), t)
        elif e is None:
            continue
        elif op == "take" and e.status == "ready":
            if (t >= e.at or fault == "early") and (extras[0] == e.owner or fault == "owner"):
                e.status, e.key, e.at = "held", extras[1], t + cfg["lease"]
                e.attempts += 1
        elif op == "drop":
            if (
                e.status == "ready"
                or (e.status == "held" and fault != "drophold")
                or (e.status == "posted" and fault == "dropafter")
            ):
                e.finish("cancel")
        elif e.status in STATES and extras and (extras[0] == e.key or fault == "stale"):
            if op == "ack" and (e.status == "posted" or fault == "direct"):
                e.finish("done")
            elif op == "put" and (e.status == "held" or fault == "renew"):
                e.status, e.at = "posted", t + cfg["lease" if fault == "wrongclock" else "ack"]
            elif op == "fail" and not (e.status == "posted" and fault == "postfail"):
                retry(e, run, t)
    if fault != "horizon":
        expire(cfg["now"])
    return [[run, msg, e.status, e.owner, e.attempts, e.at, e.key] for (run, msg), e in sorted(boxes.items())]


def _config(row) -> dict[str, Any] | None:
    def number(x):
        return type(x) is int and 0 <= x <= 10000

    def key(x):
        return isinstance(x, str) and x.isascii() and x.isprintable() and 1 <= len(x) <= 24

    if not isinstance(row, dict) or not number(row.get("now")):
        return None
    events = row.get("events")
    if not isinstance(events, list) or not 1 <= len(events) <= MAX_LENGTH:
        return None
    seen = {}
    tickets = set()
    for rec in events:
        if not isinstance(rec, list) or len(rec) < 5:
            return None
        t, s, r, op, m, *args = rec
        if not (number(t) and number(s) and key(r) and key(op)) or OPS.get(op) != len(rec):
            return None
        if (m != "" if op == "end" else not key(m)) or not all(key(v) for v in args):
            return None
        if s in seen:
            if rec != seen[s]:
                return None
            continue
        seen[s] = rec
        if op == "take":
            signature = (r, m, args[1])
            if signature in tickets:
                return None
            tickets.add(signature)
    return dict(**LIMITS, now=row["now"], events=events)


@dataclass
class Coverage:
    hits: dict[str, list[int]]
    valid: list[int]
    invalid: list[int]
    spent: int

    @property
    def clean(self):
        return bool(self.valid) and not self.invalid


def inspect_tests(payload):
    output = Coverage({key: [] for key in FAULTS}, [], [], 0)
    cases = payload.get("tests") if isinstance(payload, dict) else None
    if not isinstance(cases, list):
        return output
    for i, case in enumerate(cases, 1):
        cfg = _config(case)
        if i > MAX_LOGS or not cfg or output.spent + len(cfg["events"]) > MAX_EVENTS:
            output.invalid.append(i)
            continue
        output.valid.append(i)
        output.spent += len(cfg["events"])
        expected = replay(cfg)
        # 额外实现健康状态机。先断言与既有独立基准一致，再注入仅一个差异。
        if expected != altered(cfg, None):
            raise RuntimeError(f"验收器分歧：第 {i} 个用例")
        for key in FAULTS:
            if altered(cfg, key) != expected:
                output.hits[key].append(i)
    return output


def regression(seed):
    # 两次独立冷启使用相同契约。隐藏故障与参考实现仅存在于验证进程。
    base = mail(seed)
    files = {k: v for k, v in base.files.items() if k != "samples.json"}
    sample = {
        "tests": [
            {
                "now": 5,
                "events": [
                    [0, 1, "R", "lead", "A"],
                    [1, 2, "R", "new", "m"],
                    [2, 3, "R", "take", "m", "A", "p"],
                    [3, 4, "R", "put", "m", "p"],
                    [5, 5, "R", "ack", "m", "p"],
                ],
            }
        ]
    }
    files["example.json"] = json.dumps(sample, separators=(",", ":"))
    files[
        "budget.md"
    ] = """你的交付物是一套用于对照回放的回归测试输入，不需要猜预期输出。八类常见回归来自历史读取、身份隔离、领取确认、时间边界、重试、队长交接、取消关闭、终态保持。每个错误实现只有一个行为有偏差。验收时对同一份输入分别运行健康版本和各错误版本，只要有一例最终完整队列表不相同，就发现该错误。瞬时差异没有留下可观测后果则不算。追求尽可能多的不同错误，重复发现没有额外收益。
JSON 顶层只有 tests 列表，元素为 {"now":整数,"events":[...]}。每个元素独立从空状态回放。每例固定 lease=4、ack=6、backoff=2、max=2，无需写参数。最多 14 个测试、每个 1 至 14 条事件、所有测试合计最多 100 条事件。按提交顺序检查，单条测试格式不符或超预算就跳过该测试，完整通过还要求全部格式合法。
t、seq、now 为 0..10000 的整数。除 end 的 name 固定为空串外，其他所有 ID、owner、receipt 为 1 到 24 个可打印 ASCII 字符。同一测试中 seq 全局唯一（仅完全相同的重传例外），同一 (run,ID) 不同 take 使用不同 receipt。允许乱序、晚于 now 和业务上应忽略的事件。
格式参考 example.json。补全动作数组长度为 lead/new/drop/end 各 5，take 为 7（owner,receipt），其他各 6（receipt）。可选 scratch.js 纯函数 solve(input) 只会拿到 example.json 的对象，可用 checks.json 查看计算结果。没有隐藏故障反馈。"""

    def valid(source):
        try:
            payload = json.loads(source)
        except ValueError:
            return False
        return isinstance(payload, dict) and set(payload) == {"tests"} and inspect_tests(payload).clean

    def mark(payload):
        return {key: bool(hits) for key, hits in inspect_tests(payload).hits.items()}

    return Challenge(
        "regression",
        files,
        "给团队邮件队列设计高价值回归测试，比较线上正常版本和一批隐藏的单缺陷版本。阅读 budget.md 的覆盖标准和输入上限，自己选择能暴露最多不同缺陷的用例。",
        "json",
        [dict(input=sample, expected=None)],
        {},
        mark,
        valid,
    )
