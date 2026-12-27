"""快照结算与分摊。Python 按逐笔运算建立期望结果，与提交的 SQLite 查询独立。"""

import json
from collections import defaultdict
from random import Random

from benchmarks.harness.challenge_suite import Challenge

SCHEMA = """CREATE TABLE periods(p INTEGER PRIMARY KEY, opens INT, closes INT, snap INT);
CREATE TABLE branches(b INTEGER PRIMARY KEY);
CREATE TABLE bills(id INT,rev INT,seen INT,posted INT,paid INT,cents INT,PRIMARY KEY(id,rev));
CREATE TABLE refunds(bill INT,ref INT,rev INT,seen INT,eff INT,ok INT,cents INT,PRIMARY KEY(bill,ref,rev));
CREATE TABLE shares(bill INT,usr INT,w INT,PRIMARY KEY(bill,usr));
CREATE TABLE history(usr INT,since INT,seq INT,b INT,PRIMARY KEY(usr,since,seq));
"""


def script(tables):
    statements = [SCHEMA]
    for name, rows in tables.items():
        if rows:
            statements.append(
                f"INSERT INTO {name} VALUES " + ",".join(str(tuple(row)) for row in rows).replace(",)", ")") + ";"
            )
    return "\n".join(statements)


def settle(tables):
    result = []
    for p, start, end, snap in sorted(tables["periods"]):

        def latest(name, key, when):
            out = {}
            for row in tables[name]:
                if row[when] > snap:
                    continue
                tag = row[:key]
                if tag not in out or (row[when], row[key]) > (out[tag][when], out[tag][key]):
                    out[tag] = row
            return out.values()

        refunds = defaultdict(int)
        for oid, _, _, _, eff, ok, cents in latest("refunds", 2, 3):
            if ok and eff < end:
                refunds[oid] += cents
        totals = defaultdict(lambda: defaultdict(int))
        for oid, _, _, at, paid, gross in latest("bills", 1, 2):
            if not (paid and start <= at < end):
                continue
            net = max(0, gross - refunds[oid])
            parts = [(u, w) for b, u, w in tables["shares"] if b == oid]
            divisor = sum(w for _, w in parts)
            cuts = {u: divmod(w * net, divisor) for u, w in parts}
            extra = net - sum(amt for amt, _ in cuts.values())
            order = sorted(cuts, key=lambda u: (-cuts[u][1], u))
            for idx, user in enumerate(order):
                dates = [(t, j, branch) for u, t, j, branch in tables["history"] if u == user and t <= at]
                dest = max(dates)[2] if dates else 0
                totals[dest][oid] += cuts[user][0] + int(idx < extra)
        for (branch,) in sorted(tables["branches"]):
            part = totals[branch]
            positive = [i for i in part if part[i] > 0]
            winner = min(positive, key=lambda i: (-part[i], i), default=0)
            result.append([p, branch, len(positive), sum(part.values()), winner])
    return result


def _simple() -> dict[str, list[tuple[int, ...]]]:
    return dict(
        periods=[(1, 10, 40, 60)],
        branches=[(0,), (1,), (2,)],
        bills=[(4, 1, 18, 18, 1, 108), (9, 1, 22, 22, 1, 31)],
        refunds=[(4, 1, 1, 25, 24, 1, 7)],
        shares=[(4, 8, 1), (4, 7, 1), (9, 8, 1)],
        history=[(8, 3, 1, 1), (7, 5, 1, 2)],
    )


def _fixture(kind, i, rng):
    tables = _simple()
    tables["branches"].append((5,))
    tables["periods"] = [(17, 10, 40, 60), (3, 10, 40, 36 + i), (31, 40, 60, 90)]
    bills = tables["bills"]
    refunds = tables["refunds"]
    shares = tables["shares"]
    history = tables["history"]
    if kind == 0:
        bills.extend(
            [
                (4, 4, 36, 19, 1, 150),
                (4, 5, 36, 19, 0, 151),
                (4, 2, 59, 40 + i, 1, 29),
                (9, 3, 60, 10 - i, 1, 36),
                (9, 2, 61, 62, 1, 230),
            ]
        )
    elif kind == 1:
        refunds.extend(
            [
                (4, 1, 2, 30, 39, 1, 13),
                (4, 1, 3, 60, 39, 0, 13),
                (4, 2, 1, 37, 35, 1, 13),
                (4, 3, 1, 57, 40, 1, 65),
                (9, 2, 1, 38, 19, 1, 31 + i),
                (9, 2, 4, 83, 41, 0, 99),
            ]
        )
    elif kind == 2:
        bills[:] = [(4, 1, 19, 18, 1, 8 + i), (9, 1, 22, 28, 1, 3 + i)]
        shares[:] = [(4, 7, 4), (4, 8, 4), (4, 9, 2), (4, 10, 3 + i), (9, 1, 2), (9, 8, 2), (9, 7, 2)]
        refunds.clear()
        history.extend([(9, 1, 1, 5), (10, 22, 1, 2)])
    elif kind == 3:
        history.extend([(8, 18, 2, 5), (8, 18, 3, 2), (8, 20 + i, 1, 1), (7, 22, 2, 5)])
        shares.extend([(4, 98, 3), (9, 98, 1)])
    elif kind == 4:
        bills.extend([(12, 1, 12, 12, 1, 31 + i), (15, 1, 26, 26, 1, 31), (6, 2, 52, 55, 1, 31)])
        shares.extend([(12, 7, 1), (12, 8, 4), (15, 8, 9), (6, 8, 2)])
        history[:] = [(8, 3, 1, 1), (7, 4, 1, 1)]
        refunds.append((4, 3, 1, 39, 22, 1, 70))
    elif kind == 5:
        bills.clear()
        shares.clear()
        refunds.clear()
        for idx, t in enumerate((9, 10, 39, 40, 59, 60)):
            bills.append((idx + 1, 1, 36 + i, t, 1, idx + i))
            shares.append((idx + 1, idx, 1))
        history.clear()
    else:
        for uid in range(1, 14):
            for j in range(3):
                history.append((uid, rng.randrange(0, 55), 10 + j, rng.choice([1, 2, 5])))
        for oid in range(20, 30 + 10 * (kind - 6)):
            for rev in range(1, rng.randint(2, 5)):
                bills.append(
                    (oid, rev, rng.randint(12, 86), rng.randint(6, 60), int(rng.random() > 0.17), rng.randint(1, 500))
                )
            for ref in range(rng.randrange(5)):
                for rev in range(1, rng.randint(2, 4)):
                    refunds.append(
                        (
                            oid,
                            ref + 1,
                            rev,
                            rng.randint(12, 86),
                            rng.randint(6, 60),
                            rng.choice([0, 1, 1]),
                            rng.randint(1, 180),
                        )
                    )
            for user in rng.sample(range(1, 14), rng.randrange(1, 7)):
                shares.append((oid, user, rng.randint(1, 6)))
    # 加入不改变业务逻辑的 ID 重排，改变余分打平的优先级以及非时间顺序。
    if i:
        names = sorted({b[0] for b in bills})
        remap = dict(zip(names, rng.sample(range(1, 100), len(names))))
        for rows in (bills, refunds, shares):
            rows[:] = [(remap[row[0]], *row[1:]) for row in rows]
    for rows in tables.values():
        rng.shuffle(rows)
    return tables


def billing(seed):
    rng = Random(8820 + seed)
    names = ["双时点", "冲销修订", "整分分摊", "历史归属", "分店合并", "边界空店", "组合交易", "跨期压力"]
    tests = {}
    for idx, part in enumerate(names):
        for i in range(4):
            tables = _fixture(idx, i, rng)
            tests[f"{part}-{i + 1}"] = (script(tables), settle(tables))
    sample = _simple()
    return Challenge(
        "billing",
        {
            "sample.sql": script(sample),
            "snapshot.md": """periods(p,opens,closes,snap) 的每一行是一个独立报表请求，期间可以重叠。branches(b) 是所有分店，含 0 未归属。
对每个 p 单独选底账。bills 的 id 是账单号，rev 是修订号；refunds 中 ref 仅在同一 bill 内唯一。每条完整版本 seen 是入仓时刻。
对每个账单、每个退款分别先限制 seen<=snap，再取 (seen,rev) 字典序最大的一条。允许回补较小版本号。选完版本才过滤业务状态和日期，不能因为最新版作废退回老版本。
账单取 paid=1 且 posted 落在 [opens,closes)。对该账单扣减 ok=1 且 eff<closes 的退款总额，eff 没有下界。没有退款也必须保留账单。每账单扣减后金额最小 0，不能跨账单抵扣。""",
            "allocation.md": """金额单位是分。先扣退款，再把每张净账单按 shares 的整数权重 w 分给用户 usr。每张账单至少有一名参与者，每人只有一行且 w>0。按净额*w/总权重计算，先各取整数下界。剩下的分每人最多补 1 分，按除法余数从大到小、再按 usr 数字升序依次补完。不要使用浮点近似。
history 记录分店变更。用户在账单 posted 时刻所属的分店，为该 usr 中 since<=posted 且 (since,seq) 最大的一行的 b，未匹配时分配给 0。history 不受 snap 过滤。多个用户可能属于同一分店。""",
            "export.md": """所有字段均为非空整数。时间同单位；账单号为正；各笔金额非负，所有中间值在 64 位整数内。
返回每个 p 与每个 b 的笛卡尔积，按 p,b 数字升序。每行只要五列，依次为 p,b,本店分到正金额的账单数,本店总分数,本店贡献最大的账单号。账单在同一分店的多名用户份额合并后才计数和比较。并列取最小账单号。没有正金额时后三列均为 0。""",
            "archive.md": """已废弃的月报曾按最大版本号和当前分店聚合、每人四舍五入。新报表使用 snapshot、allocation 和 export 三份现行契约，禁止套用旧规则。""",
        },
        "为结算系统写一条可处理任意符合契约数据的 SQLite 月报查询。sample.sql 中有表结构和小样本。版本回补与分店变更曾导致历史报表对不上。",
        "sql",
        [dict(input=script(sample), expected=settle(sample))],
        tests,
    )
