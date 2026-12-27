"""开放分工的难题集。每道题 32 项隐藏验收，调度与可执行交付物分开计。"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Callable

from benchmarks.harness.mode_box import execute

PATHS = {
    "single": "只用当前会话独立完成，不创建子代理、其他会话或团队。",
    "threads": "用 create_thread 创建两个本地普通会话协作。两者都要亲自查阅题目文件。用 wait_threads 等待并 read_thread 取回两份结果，不使用团队和子代理。",
    "team": "请队长用 team_task 给 build 和 review 两位成员分工。两人都要亲自查阅题目文件，等两人完成后汇总，不另开线程或子代理。",
    "subagents": "调用两次 subagent 派 build 和 review 协作。两人都要亲自查阅题目文件，等两份完成通知后汇总，不另开线程或团队。",
}
LABELS = {"mail": "跨会话投递", "billing": "跨期对账", "release": "升级排程", "incident": "事故还原"}


def same(value, expected):
    if isinstance(expected, dict):
        return (
            isinstance(value, dict)
            and set(value) == set(expected)
            and all(same(value[k], v) for k, v in expected.items())
        )
    if isinstance(expected, list):
        return (
            isinstance(value, list) and len(value) == len(expected) and all(same(a, b) for a, b in zip(value, expected))
        )
    if type(expected) in (float, int):
        return type(value) in (float, int) and value == expected
    return type(value) is type(expected) and value == expected


@dataclass
class Challenge:
    name: str
    files: dict[str, str]
    work: str
    language: str
    examples: list[dict]
    tests: dict[str, tuple]
    diagnose: Callable | None = None
    validate: Callable[[str], bool] | None = None
    output_name: str = ""

    @property
    def artifact(self):
        return self.output_name or "solution." + self.language

    @property
    def public(self):
        return {"artifact": self.artifact, "language": self.language, "examples": self.examples}

    def prompt(self, mode):
        check_label = "样例的实际输出和预期" if self.language != "json" else "JSON 语法和顶层字段名，不判业务正确性"
        runtime = {
            "js": "QuickJS 纯函数 function solve(input)，同步返回 JSON 兼容值。无宿主 API，不要用模块语法。每个数据集有 1.5 秒、96 MiB 的执行上限。",
            "sql": "仅提交一条只读 SQLite 查询，支持窗口函数。",
            "json": "只写一个标准 JSON 对象，按题面字段名交付。",
        }[self.language]
        return (
            PATHS[mode]
            + "\n"
            + self.work
            + "\n"
            + "自行决定解题与复核方法。分派时将文件名和工具限制一并告知。可读文件："
            + "、".join(self.files)
            + "。"
            + f"最终必须把完整交付物写入 {self.artifact}（不加 Markdown 围栏）。{runtime}"
            + f"只用 read、write 进行文件操作。每次写入后可 read checks.json 看{check_label}，可重写同一个文件修正。"
            + "只允许写题面明确指定的文件。不能运行命令、联网或嵌套派发。最后主会话简短说明交付及核查情况。"
        )

    def grade(self, source):
        if self.language == "json":
            try:
                payload = json.loads(source)
            except ValueError:
                payload = {}
            assert self.diagnose is not None
            checks = self.diagnose(payload if isinstance(payload, dict) else {})
        else:
            actual = execute(self.language, source, [inp for inp, _ in self.tests.values()])
            if any(row.get("error", "").startswith("runner:") for row in actual):
                raise RuntimeError("隔离进程异常，不能判作模型答错")
            checks = {
                key: "value" in row and same(row["value"], expected)
                for (key, (_, expected)), row in zip(self.tests.items(), actual, strict=True)
            }
        if len(checks) != 32:
            raise ValueError(f"{self.name} 隐藏验收数量 {len(checks)}")
        return checks

    def dispatched(self, mode, events, result):
        ok = [r for r in events if r["ok"]]
        parent = result["parent"]

        def actor(owner):
            return [r for r in ok if not r["sub"] and r["session"] == owner]

        def dispatched(tool):
            return {r["child"] for r in actor(parent) if r["tool"] == tool and r.get("child")}

        def reads(steps):
            return sum(r["tool"] == "read" and r["file"] in self.files for r in steps)

        subs, threads = dispatched("subagent"), dispatched("create_thread")
        members, tasks = result["members"], result["tasks"]
        if mode == "single":
            return (
                not any((members, subs, threads, tasks, result["sub_finished"]))
                and len(actor(parent)) == len(ok)
                and reads(ok) > 0
            )
        if mode == "threads":
            return (
                not any((members, tasks, subs))
                and len(threads) == 2
                and threads <= dispatched("read_thread")
                and any(r["tool"] == "wait_threads" for r in actor(parent))
                and all(reads(actor(s)) for s in threads)
            )
        if mode == "team":
            return (
                not (subs or threads)
                and members.get("leader") == parent
                and all(
                    role in members and reads(actor(members[role])) and any(t["owner"] == role for t in tasks)
                    for role in ("build", "review")
                )
                and all(t["status"] == "completed" for t in tasks)
            )
        return (
            mode == "subagents"
            and not any((members, tasks, threads))
            and len(subs) == 2
            and {r.get("agent") for r in actor(parent) if r["tool"] == "subagent"} == {"build", "review"}
            and subs == set(result["sub_finished"])
            and result["sub_notices"] >= 2
            and not result["sub_errors"]
            and all(result["sub_calls"].get(s, 0) > 0 for s in subs)
            and reads([r for r in ok if r["sub"]]) >= 2
        )


def make(name, seed):
    if name == "project":
        from benchmarks.harness.challenge_project import Project

        return Project(seed)

    if name == "regression":
        from benchmarks.harness.challenge_regression import regression

        return regression(seed)

    from benchmarks.harness.challenge_incident import incident
    from benchmarks.harness.challenge_mail import mail
    from benchmarks.harness.challenge_release import release
    from benchmarks.harness.challenge_billing import billing

    return {"mail": mail, "release": release, "billing": billing, "incident": incident}[name](seed)


def schedule(rounds=2):
    # 每四题内，四种模式在每个顺位各出现一次。下一轮反向，应用每次冷启。
    modes = ("single", "team", "subagents", "threads")
    order = (0, 1, 3, 2)
    batch = [(name, modes[(i + j) % 4]) for i, name in enumerate(LABELS) for j in order]
    for rnd in range(rounds):
        for task, mode in batch if rnd % 2 == 0 else reversed(batch):
            yield rnd + 1, task, mode


def series(rounds=2, suite="all"):
    """原四题保持固定顺序，开放式回归测试题追加在后，结果可分开分析。"""
    if suite == "project":
        # 补充实验的 96 分与正式单题的 32 分分开。all 仍专指五题正式矩阵。
        order = ("team", "threads", "single", "subagents")
        for r in range(rounds):
            for mode in order if not r % 2 else reversed(order):
                yield r + 1, "project", mode
        return
    if suite not in ("all", "core", "regression"):
        raise ValueError(suite)
    if suite in ("core", "all"):
        yield from schedule(rounds)
    if suite in ("regression", "all"):
        order = ("threads", "subagents", "single", "team")
        for r in range(rounds):
            for mode in order if not r % 2 else reversed(order):
                yield r + 1, "regression", mode
