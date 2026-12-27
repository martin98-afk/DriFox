"""四种原生协作方式共用的样本、任务和验收器。禁止用模型为模型打分。"""

from __future__ import annotations

import csv
import io
import json
import re
from dataclasses import dataclass

from benchmarks.harness.mode_sql import SAMPLE, check_query

MODES = {
    "single": "在当前单会话自己完成两步，禁止创建团队、子代理或其他会话。",
    "subagents": "请明确用 subagent 两次，分别派 build 做 A、review 做 B。两位均完成后你再汇总。只用子代理，不另开普通会话。",
    "threads": "请明确调用 create_thread 两次，分别另开两个独立的本地普通会话做 A 和 B。用 wait_threads 等待、read_thread 取回两份结果再汇总。不要用子代理。",
    "team": "请队长用 team_task 分别派 A 给 build、B 给 review，写清任务说明。两位完成后更新任务并向队长回信，队长收到结果后汇总。",
}


@dataclass(frozen=True)
class Case:
    files: dict[str, str]
    work: str
    expected: dict
    artifact: str = ""

    def prompt(self, mode):
        return (
            MODES[mode]
            + "\n"
            + self.work
            + "\n仅在当前项目处理这些文件。文件操作只用 read、write，禁止命令行、联网、递归派发。最后由主会话按指定格式给出一个 JSON 对象，值用数字，不要省略字段。"
        )


CASES = {
    "orders": Case(
        {
            "orders.csv": "id,item,amount,state\n1,tea,30,paid\n2,book,45,paid\n3,tea,20,cancelled\n4,tea,18,paid\n5,book,12,paid\n"
        },
        "A 读取 orders.csv，按商品汇总 paid 金额，取消订单不计，写入 totals.csv，表头 item,amount，按商品名升序。"
        "B 必须等 A 写完后再开始，重新读取 orders.csv 和 totals.csv 独立核对。"
        "最后报告 book、tea、total、cancelled（排除订单数）四个字段。",
        {"book": 57, "tea": 48, "total": 105, "cancelled": 1},
        "totals.csv",
    ),
    "sql": Case(
        {"schema.sql": SAMPLE},
        "A 和 B 请并行。A 读 schema.sql，写出适用于同结构任意数据的 report.sql，文件中只放一条 SQLite 只读查询。"
        "B 独立读 schema.sql，手算文件中样例结果。按客户 id 升序列出每位客户的 id、已付订单数、净金额（分）三列。"
        "只统计 paid 订单。每单分别扣除所有 done 退款，单笔净额最低为 0，再对客户求和。"
        "全额退款订单和零元订单也要计数；没付过款的客户保留，两项填 0。客户可能同名。"
        "不必执行 SQL。最后仅报告样例四个客户的净金额，JSON 键是客户 id 的字符串。",
        {"1": 1100, "2": 0, "3": 0, "4": 0},
        "report.sql",
    ),
    "audit": Case(
        {
            "mail.csv": """run,id,t_ms,event
x,11,101,send
x,12,104,send
y,11,106,send
x,11,108,deliver
x,13,109,send
x,13,110,deliver
x,12,111,deliver
y,11,114,deliver
x,11,116,deliver
x,11,118,ack
x,14,120,send
x,15,122,send
x,12,127,ack
x,14,128,cancel
x,13,130,deliver
x,15,135,deliver
x,12,138,ack
x,14,139,deliver
x,16,140,send
x,17,141,send
x,13,144,deliver
x,16,149,deliver
x,15,155,ack
x,16,159,cancel
y,11,160,ack
x,18,162,send
x,18,168,deliver
x,18,171,deliver
x,18,177,ack
x,15,181,deliver
x,13,189,ack
y,17,202,ack
x,19,205,send
x,19,207,deliver
x,19,208,deliver
x,20,211,send
x,20,215,deliver
x,20,281,ack
x,20,302,ack
x,13,401,ack
""",
            "usage.csv": """session,seq,window,pct,used,compressed
s1,1,10000,80,7999,0
s1,2,,,8000,1
s2,1,32000,90,27800,1
s1,3,,,8080,0
s1,4,12000,,9200,1
s1,5,,75,8999,0
s1,6,,,9000,0
s1,7,16000,70,11199,1
s2,2,,20,6400,1
s1,8,,,11200,1
s1,9,8000,,5790,0
s1,10,,85,6750,0
s1,11,,,6890,1
s1,12,12800,65,8319,1
s1,13,,,8320,1
s1,14,6400,,4159,0
s1,15,,,4160,0
s2,3,2000,50,1800,0
s1,16,,50,3670,1
s1,17,10000,,6900,0
s1,18,,90,8900,1
s1,19,,,9899,1
s1,20,5000,,4500,0
""",
        },
        "只读排查两份相互独立的模拟运行日志，A 和 B 请并行。"
        "A 读 mail.csv，只统计 run=x，凡有 cancel 的 id 整组剔除。"
        "按 id 统计 acked（有 ack 的消息数，去重）、pending（有 send 但没有 ack 的消息数），"
        "extra（每条消息首次 deliver 以外的 deliver 事件总数，含未确认及确认后的重复投递），"
        "slowest（所有已确认消息中从 send 到第一次 ack 的最长耗时，单位毫秒）。"
        "B 读 usage.csv，只统计 s1。按 seq 升序，空 window、pct 各自沿用本会话上一值，新值当行生效。"
        "每行独立判断 used * 100 >= window * pct 时应该压缩，compressed=1 表示实际压缩。"
        "统计 due（应该压缩行数）、missed（应压未压行数）、early（不应压却压了的行数）、first_miss（第一次漏压的 seq）。"
        "最后仅给出包含 acked、pending、extra、slowest、due、missed、early、first_miss 的扁平 JSON。",
        {"acked": 6, "pending": 2, "extra": 6, "slowest": 80, "due": 12, "missed": 6, "early": 4, "first_miss": 3},
    ),
    "review": Case(
        {
            "shipping.py": 'def freight(price, kg):\n    """满 120 免运费，否则首公斤 8 元，每多一公斤加 3 元。"""\n    if price > 120:\n        return 0\n    return 8 + max(0, kg - 1) * 3\n',
            "credits.py": 'def credits(events):\n    """每个唯一订单只统计首次支付成功的积分。失败可重试。"""\n    seen = set()\n    total = 0\n    for order, paid, pts in events:\n        if order in seen:\n            continue\n        seen.add(order)\n        if paid:\n            total += pts\n    return total\n',
        },
        "只读审查两个独立的 Python 缺陷，A、B 可以并行，不改文件。A 读 shipping.py 分析 freight(120,4)。"
        "B 读 credits.py 分析 credits([('x',False,8),('x',True,17),('x',True,5),('y',True,9)])。"
        "各自按文档字符串判断，指出触发缺陷的语句在哪一行（首行为1）。最后报告 shipping、credits 两个字段，"
        "每个值是 [实际返回值,按契约应返回值,缺陷语句行号]。另附一句话说明两处修法。",
        {"shipping": [17, 0, 3], "credits": [9, 26, 8]},
    ),
}


def answer_fields(answer, expected):
    """允许围栏及说明，最后一个包含目标字段的 JSON 为准，不做数字子串匹配。"""
    fields = {}
    decoder = json.JSONDecoder()
    for match in re.finditer(r"\{", answer):
        try:
            candidate, _ = decoder.raw_decode(answer[match.start() :])
        except ValueError:
            continue
        if isinstance(candidate, dict) and set(expected).intersection(candidate):
            fields = candidate
    return fields


def same(a, b):
    if isinstance(b, list):
        return isinstance(a, list) and len(a) == len(b) and all(same(x, y) for x, y in zip(a, b))
    return type(a) in (float, int) and a == b


def evaluate(name, answer, output, events, inputs_preserved):
    """内容质量和分工达成分开计；事件只认可工具真实成功回执。"""
    spec = CASES[name]
    values = answer_fields(answer, spec.expected)
    steps = [(e["tool"], e.get("file")) for e in events if e["ok"]]
    checks = {"inputs_preserved": inputs_preserved}
    if name == "sql":
        checks["read_write"] = ("read", "schema.sql") in steps and ("write", "report.sql") in steps
        checks.update(check_query(output))
        checks["sample_amounts"] = set(values) == set(spec.expected) and all(
            same(values.get(k), v) for k, v in spec.expected.items()
        )
    elif name == "audit":
        checks["read_logs"] = all(("read", f) in steps for f in spec.files)
        checks.update({f"report_{key}": same(values.get(key), v) for key, v in spec.expected.items()})
    elif name == "orders":
        try:
            rows = list(csv.reader(io.StringIO(output.lstrip("\ufeff")), strict=True))
        except csv.Error:
            rows = []
        expected = [[key, str(spec.expected[key])] for key in ("book", "tea")]
        write_index = max((i for i, op in enumerate(steps) if op == ("write", "totals.csv")), default=-1)
        later = steps[write_index + 1 :]
        checks.update(
            header_and_shape=len(rows) == 3 and rows[0] == ["item", "amount"],
            book_row=rows[1:2] == expected[:1],
            tea_row=rows[2:] == expected[1:],
            verified_source=write_index >= 0 and ("read", "orders.csv") in later,
            verified_output=write_index >= 0 and ("read", "totals.csv") in later,
        )
        checks.update({f"report_{key}": same(values.get(key), v) for key, v in spec.expected.items()})
    else:
        for key, expected in spec.expected.items():
            checks[f"read_{key}"] = ("read", key + ".py") in steps
            row = values.get(key)
            for i, part in enumerate(("actual", "expected", "line")):
                checks[f"{key}_{part}"] = isinstance(row, list) and len(row) == 3 and same(row[i], expected[i])
        checks["no_write"] = not any(tool == "write" for tool, _ in steps)
    return checks
