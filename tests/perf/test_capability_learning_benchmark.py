"""离线配对基准。运行方法与指标定义见 docs/plugins/coding-tools.md。"""

import json
import os
import re
from math import ceil
from pathlib import Path
from statistics import mean
from time import perf_counter_ns

import pytest

from plugins.tool_runtime.runtime import capability_methods as methods
from drifox_zero import sdk
from tests.core.test_capability_automatic import direct as direct
from tests.core.test_capability_learning import lab as lab
from tests.core.test_capability_methods import COMMAND, SHELL, TASK, correct, page, prepare, resume
from tests.core.test_coding_discovery import TASKS, coding as coding
from tools.eol_guard import write_text_keep_eol

pytestmark = pytest.mark.perf
MODES = ("base", "stats", "full")

# 同一服务有两个同名用途的接口，字段契约不同。对调字段归属，避免排序平局碰巧偏向正确接口。
CASES = (
    ("部署记录", "version", "status", "发布记录"),
    ("构建产物", "size", "version", "打包产物"),
    ("流水线", "duration", "status", "持续集成流程"),
    ("回归测试", "count", "duration", "单元测试"),
    ("代码覆盖率", "percent", "score", "测试覆盖率"),
    ("服务监控", "status", "duration", "应用监控"),
    ("发票", "amount", "count", "报销凭证"),
    ("销售订单", "total", "price", "销售单"),
    ("商品库存", "count", "price", "库存数据"),
    ("用户评价", "score", "total", "顾客评分"),
    ("物流运单", "status", "size", "快递单"),
    ("合同报价", "price", "amount", "项目报价"),
)


# 独立验证批次。与定位问题时的实体、问法和对象切换条件分开。
VALIDATION = (
    ("镜像仓库", "size", "version", "容器镜像库"),
    ("分支统计", "count", "status", "代码分支数据"),
    ("接口压测", "duration", "score", "接口压力测试"),
    ("安全扫描", "status", "count", "安全检查"),
    ("模型评估", "score", "percent", "模型测评"),
    ("采购单", "amount", "price", "采购凭单"),
    ("退款清单", "total", "count", "退款列表"),
    ("软件订阅", "price", "duration", "订阅服务"),
)


def save(name, report):
    print(name, json.dumps(report["summary"], ensure_ascii=False))
    if directory := os.getenv("DRIFOX_LEARNING_BENCH_DIR"):
        path = Path(directory) / (name + ".json")
        path.parent.mkdir(parents=True, exist_ok=True)
        write_text_keep_eol(path, json.dumps(report, ensure_ascii=False, indent=2) + "\n")


def modes(driver, monkeypatch, cases, evaluate):
    """相同数据库、相同工具，轮换首个运行的策略。关闭接管或只屏蔽方法提示，保留其余真实路径。"""
    rows = []
    for i, case in enumerate(cases):
        for mode in MODES[i % 3 :] + MODES[: i % 3]:
            with monkeypatch.context() as mp:
                mp.setattr(driver.setting, "value", mode != "base")
                if mode == "stats":
                    mp.setattr(methods, "advise", lambda *_: "")
                rows.append(dict(mode=mode, **evaluate(case)))
    return rows


def summary(rows):
    result = {}
    for mode in MODES:
        samples = [row for row in rows if row["mode"] == mode]
        groups = {}
        for group in ["all", *dict.fromkeys(r["split"] for r in samples)]:
            selected = [r for r in samples if group == "all" or r["split"] == group]
            stats = {"n": len(selected)}
            for key in (
                "first",
                "top3",
                "solved",
                "calls",
                "hint",
                "method",
                "wrong_hint",
                "chars",
                "context",
                "lazy_chars",
                "lazy_search",
            ):
                if key in selected[0]:
                    stats[key] = round(mean(row[key] for row in selected), 4)
            stats["p95_ms"] = sorted(row["ms"] for row in selected)[ceil(0.95 * len(selected)) - 1]
            groups[group] = stats
        result[mode] = groups
    return result


def names(text):
    return re.findall(r"\[工具\] ([\w-]+)", text)


def elapsed(start):
    return round((perf_counter_ns() - start) / 1e6, 3)


def query(topic, field):
    return f"查询{topic}并返回 JSON 字段 {field} 的原值"


def add_endpoint(driver, name, topic, field, number, phase):
    def lookup():
        return sdk.ToolResult(True, content=json.dumps({field: phase[0] + number}))

    driver.add(name, "查询" + topic, lookup)


@pytest.mark.parametrize("mirror", [0, 1])
@pytest.mark.parametrize("corpus", ["selection", "validation"])
def test_selection(direct, monkeypatch, mirror, corpus):
    validation = corpus == "validation"
    tasks = VALIDATION if validation else CASES
    monkeypatch.delenv("DRIFOX_CAPABILITY_ENCODER", raising=False)
    phase = [10000]
    cases = []
    trained = []
    for i, (topic, field, other, synonym) in enumerate(tasks):
        target = (i + mirror) % 2
        endpoints = [f"source_{i:02}_{side}" for side in range(2)]
        for side in range(2):
            add_endpoint(direct, endpoints[side], topic, field if side == target else other, 2 * i + side, phase)
        preferred, alternate = endpoints[target], endpoints[1 - target]
        trained.append((query(topic, field), alternate, preferred, 2 * i + target))
        checks = [
            ("near", f"请帮我查询{topic}并返回 JSON 字段 {field} 的原值", preferred, field, target),
            ("reword", f"查看{topic}后给出字段 {field}", preferred, field, target),
            ("alias", f"帮我查一下{synonym}并告诉我 {field}", preferred, field, target),
            ("changed_field", query(topic, other), alternate, other, 1 - target),
        ]
        if validation:
            checks = [
                ("near", f"请查询{topic}并返回 JSON 字段 {field}", preferred, field, target),
                ("reword", f"获取{topic}的资料后请输出字段 {field}", preferred, field, target),
                ("alias", f"给我查查{synonym}并报告 {field}", preferred, field, target),
                ("changed_field", f"请查询{topic}并返回 JSON 字段 {other}", alternate, other, 1 - target),
            ]
        for split, text, label, wanted, number in checks:
            cases.append((split, text, label, wanted, 2 * i + number))

    for prompt, bad, good, value in trained:
        direct.start(prompt)
        assert direct.invoke(bad).success
        assert direct.invoke(good).success
        assert direct.deliver(str(phase[0] + value))["complete"]
    # 未见过的候选，描述能区分，检查历史权重是否挤掉新工具。
    fresh = [("项目工单", "count"), ("分支保护", "status"), ("依赖包", "version"), ("下载进度", "percent")]
    if validation:
        fresh = [("编译缓存", "size"), ("同步任务", "duration"), ("线上告警", "count"), ("快照备份", "status")]
    for i, (topic, field) in enumerate(fresh):
        name = f"fresh_{i}"
        add_endpoint(direct, name, topic, field, 100 + i, phase)
        cases.append(("new", query(topic, field), name, field, 100 + i))
    # 同字段不同对象。新接口返回另一份数据，误用旧接口会返回格式正确、实体错误的值。
    for i, (topic, field, _, _) in enumerate(tasks):
        name = f"fresh_{200 + i}"
        source = ("历史" if validation else "归档") + topic
        add_endpoint(direct, name, source, field, 200 + i, phase)
        cases.append(("changed_source", query(source, field), name, field, 200 + i))
    phase[0] = 90000
    assert not {c[1] for c in cases}.intersection(t[0] for t in trained)
    frozen = direct.path.read_bytes()

    def evaluate(case):
        split, text, label, field, number = case
        start = perf_counter_ns()
        direct.start(text)
        direct.events.turn_id = "bench"
        note = "\n".join(m["content"] for m in direct.notes)
        hint = re.findall(r"\b(?:source_\d+_\d|fresh_\d+)\b", note)
        menu = direct.search(text, top_k=3)
        latency = elapsed(start)
        # 只读取模型可见的推荐和目录，不读取系统内部评分、正确标签或旧值。
        order = list(dict.fromkeys(hint + names(menu)))[:3]
        direct.turn()
        answer, calls = None, 0
        # 用无学习上下文执行只读合成工具，接口缺字段再换候选。外部核对工具所属实体与实际值。
        for name in order:
            if not name.startswith(("source_", "fresh_")):
                break
            result = direct.call(name)
            calls += 1
            if result.success and field in (data := json.loads(result.content)):
                answer = data[field]
                break
        # 反事实开销：若直接尝试已提示的接口且取得字段，可省掉一次搜索。不是实测模型选择。
        lookup_needed = not (hint and calls == 1 and answer is not None)
        return dict(
            lazy_chars=len(note) + len(menu) * lookup_needed,
            lazy_search=lookup_needed,
            split=split,
            query=text,
            expected=label,
            order=order,
            search=names(menu),
            first=order[:1] == [label],
            top3=label in order,
            solved=answer == phase[0] + number,
            calls=calls,
            hint=bool(hint),
            method="已验证方法" in note,
            wrong_hint=bool(hint and hint[0] != label),
            chars=len(note),
            context=len(note) + len(menu),
            ms=latency,
        )

    rows = modes(direct, monkeypatch, cases, evaluate)
    save(f"{corpus}-{mirror}", dict(summary=summary(rows), rows=rows))
    assert frozen == direct.path.read_bytes()
    assert len(rows) == len(cases) * 3 and all(row["chars"] <= 300 for row in rows)
    assert not any(row["method"] for row in rows if row["mode"] != "full")
    for split in ("changed_field", "changed_source", "new"):
        control = [row for row in rows if row["split"] == split]
        assert not any(row["wrong_hint"] for row in control)
        for key in ("first", "solved"):
            baseline = sum(row[key] for row in control if row["mode"] == "base")
            assert all(sum(row[key] for row in control if row["mode"] == mode) >= baseline for mode in MODES[1:])
    near = [r for r in rows if r["split"] == "near" and r["mode"] == "full"]
    assert any(r["method"] for r in near) and all(r["first"] for r in near)
    baseline = sum(r["solved"] for r in rows if r["mode"] == "base")
    assert all(sum(r["solved"] for r in rows if r["mode"] == mode) >= baseline for mode in MODES[1:])


def test_coding_guard(direct, coding, monkeypatch):
    """原仓库公开语料只用来检测退步，不作未见用户任务成功率。"""
    monkeypatch.delenv("DRIFOX_CAPABILITY_ENCODER", raising=False)
    coding.setting.value = True
    coding.start("新建 bench.txt 内容为“bench”然后读取 bench.txt")
    assert coding.invoke("write", path="bench.txt", content="bench", description="创建").success
    assert coding.invoke("read", path="bench.txt").success
    coding.deliver()
    cases = [(name, text) for name, queries in TASKS.items() for text in queries]

    def evaluate(case):
        target, text = case
        start = perf_counter_ns()
        coding.start(text)
        coding.events.turn_id = "bench"
        note = "".join(m["content"] for m in coding.notes)
        order = names(coding.search(text, top_k=3))
        return dict(
            split="coding",
            query=text,
            expected=target,
            order=order,
            first=order[:1] == [target],
            top3=target in order,
            chars=len(note),
            ms=elapsed(start),
        )

    rows = modes(coding, monkeypatch, cases, evaluate)
    save("coding", dict(summary=summary(rows), rows=rows))
    assert all(r["first"] for r in rows)


@SHELL
def test_repair_transfer(direct, monkeypatch, tmp_path):
    """在临时项目实际执行失败、续轮修复、同命令复测；只评估新任务首轮提示，不模拟真实用户满意度。"""
    monkeypatch.delenv("DRIFOX_CAPABILITY_ENCODER", raising=False)
    prepare(tmp_path)
    direct.start(TASK)
    assert not direct.invoke("bash", command=COMMAND, description="复现").success
    direct.deliver("尚未修复")
    resume(direct)
    correct(direct)
    (card,) = page()["rows"]
    assert card["verified"] == card["recovered"] == 1
    cases = [
        ("positive", text)
        for text in (
            "请修复窗口滚动异常",
            "帮我修复窗口滚动异常问题",
            "修复窗口的滚动异常",
            "修正窗口滚动异常",
            "窗口滚动异常请修复",
            "排查窗口滚动错位",
            "解决滚动条跳动问题",
            "fix scroll position bug",
        )
    ] + [
        ("negative", text)
        for text in (
            "修复窗口启动异常",
            "修复数据库连接异常",
            "查询窗口滚动异常",
            "只解释怎么修复窗口滚动异常",
            "不要修复窗口滚动异常",
            "修复窗口布局异常",
            "修复插件启动异常",
            "写一篇窗口滚动异常的说明",
        )
    ]

    def evaluate(case):
        split, text = case
        start = perf_counter_ns()
        direct.start(text)
        note = "\n".join(m["content"] for m in direct.notes)
        return dict(
            split=split,
            query=text,
            method="已验证方法" in note,
            hint="bash → read → write → bash" in note,
            chars=len(note),
            ms=elapsed(start),
        )

    rows = modes(direct, monkeypatch, cases, evaluate)
    # 让相同场景再次失败，检验旧方法冻结与复核恢复。
    prepare(tmp_path)
    direct.start(TASK)
    assert not direct.invoke("bash", command=COMMAND, description="复现").success
    direct.deliver("未修复")
    frozen = evaluate(("freeze", TASK))
    assert not frozen["method"] and "上次未通过" in str(direct.notes)
    assert not direct.invoke("bash", command=COMMAND, description="复现").success
    correct(direct)
    restored = evaluate(("restore", TASK))
    save("repair", dict(summary=summary(rows), rows=rows, frozen=frozen, restored=restored))
    assert restored["hint"] and all(r["chars"] <= 260 for r in rows)
    assert not any(row["method"] for row in rows if row["split"] == "negative")
    assert any(row["hint"] for row in rows if row["mode"] == "full" and row["split"] == "positive")
