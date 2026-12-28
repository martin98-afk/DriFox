"""独立迁移题。公开规格与隐藏判分分离，未向被测项目提供参考程序。"""

import json
from itertools import combinations
from random import Random

from .challenge_suite import Challenge


def _cost(data, revised):
    groups = {}
    for stamp, customer, units in sorted(data["orders"], key=lambda row: row[0]):
        day = (stamp + data["offset"]) // 1440
        key = (customer, day)
        group = groups.setdefault(key, [0, 0])
        start = group[0]
        end = start + units
        group[1] += sum(9 if j < 3 else 6 for j in range(start, min(end, 8))) + 4 * max(0, end - max(8, start))
        group[0] = end
    out = []
    for (who, day), (units, fee) in sorted(groups.items()):
        if revised and who in data.get("members", []):
            fee = (fee * 7 + 5) // 10
        out.append([who, day, units, min(fee, 71)])
    return out


def _packing(data):
    best = None
    for n in range(len(data["lots"]) + 1):
        for selected in combinations(data["lots"], n):
            codes = sorted(item[0] for item in selected)
            if any(parent and parent not in codes for _, _, _, parent in selected):
                continue
            if any(a in codes and b in codes for a, b in data["conflicts"]):
                continue
            weight = sum(item[1] for item in selected)
            if weight <= data["capacity"]:
                rank = (-sum(item[2] for item in selected), weight, codes)
                if best is None or rank < best:
                    best = rank
    assert best is not None
    return [-best[0], best[1], best[2]]


def transfer(name, seed=17):
    rng = Random(seed + 90311)
    data: dict
    hidden: dict
    tests = {}
    if name == "packing":
        work = "实现仓库配载优化，请按照约束查找全局最优组合并验证边界。"
        files = {
            "items.md": "输入 {capacity,lots,conflicts}。lots 最多 16 项，每项 [唯一整数编号,非负整数重量,整数价值,依赖编号]。"
            "所有编号为正，依赖为 0 表示无依赖。每项最多一次，可空载。",
            "constraints.md": "选中一项必须同时装上其依赖项。允许循环依赖，可以整体选中。"
            "conflicts 为互斥编号对数组，冲突的两项不能同时装。总重量不得超过非负整数 capacity。",
            "score.md": "返回 [总价值,总重量,升序编号数组]。先最大化总价值，再最小化重量，再选编号数组数值字典序最小者。"
            "公共前缀相同则短者更小。数值绝对值均不超过一万。",
        }
        for i in range(32):
            ids = rng.sample(range(1, 25), i % 12 + 1)
            lots = [[k, rng.randrange(6), rng.randrange(-2, 8), rng.choice([0, 0, *ids])] for k in ids]
            conflicts = [rng.sample(ids, 2) for _ in range(i % 5)] if len(ids) > 1 else []
            data = dict(lots=lots, conflicts=conflicts, capacity=i % 13)
            tests[str(i)] = (data, _packing(data))
    elif name in ("tariff", "revision"):
        changed = name == "revision"
        work = "继续修改已有实现，按新版规则补齐会员折扣并验证原规则。" if changed else "实现订单分日计价并验证边界。"
        files = {
            "wire.md": "输入 {orders,offset}。订单为 [UTC 分钟整数,客户字符串,正整数件数]，无序且可重复，每条独立计价。"
            "offset 为本地时差分钟，日号按本地分钟除以 1440 向下取整，可为负。",
            "rates.md": "每个客户每天独立累计，前 3 件每件 9，第 4 至 8 件每件 6，其后每件 4。每天每位客户最多收费 71。"
            "订单最多十万条，单笔件数最多一百万。整数运算不溢出 JS 安全整数。",
            "result.md": "返回所有有订单的 [客户,日号,总件数,实收] 构成的数组，先按客户 ASCII 升序，再按日号数值升序。"
            "客户字符串可含标点和数字。",
        }
        if changed:
            files["update.md"] = "可选 members 字符串数组。名单内客户按每天未封顶的总费打七折，四舍五入到整数后再封顶。"
            files["update.md"] += "字段缺失时没有会员，其他规则保持不变。"
        customers = ["a:1", "a", "10", "2", "__proto__", "Z"]
        for i in range(32):
            offset = rng.choice([-660, 0, 330, 480])
            orders = [
                [rng.choice([-1441, -1, 0, 1, 1439, 1440]) - offset, rng.choice(customers), rng.randint(1, 17)]
                for _ in range(i)
            ]
            if i == 31:
                orders += [[0, "bulk", 1000000]] * 150
            data = dict(orders=orders, offset=offset)
            if changed and i % 4:
                data["members"] = rng.sample(customers, 4)
            tests[str(i)] = (data, _cost(data, changed))
    else:
        raise ValueError(name)
    sample, expected = tests["3"]
    examples = [dict(input=sample, expected=expected)]
    del tests["3"]
    if name == "packing":
        hidden = dict(capacity=1, lots=[[2, 1, 4, 10], [10, 0, 1, 2], [3, 1, 5, 0]], conflicts=[[2, 3]])
        tests["32"] = (hidden, _packing(hidden))
    else:
        hidden = dict(orders=[[-1, "Q", 3], [0, "Q", 19]], offset=0)
        if name == "revision":
            hidden["members"] = ["Q"]
        tests["32"] = (hidden, _cost(hidden, name == "revision"))
    files["example.json"] = json.dumps(examples)
    return Challenge(name, files, work, "js", examples, tests)
