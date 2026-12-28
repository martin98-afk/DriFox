"""六端综合难题。生成器和验收器留在父进程，客户端只见自然语言任务和合成资料。"""

import itertools
import random
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from fractions import Fraction

from .general_scenarios import Files, parse, table


@dataclass(frozen=True)
class Problem:
    prompt: str
    inputs: Files
    output: str
    grade: Callable[[str], dict[str, bool]]


def salon(rng: random.Random) -> Problem:
    # 已知可行分组只用于生成兼容的限制。评分不比较参考分组或桌内顺序。
    people = list("ABCDEFGHIJKLMNOP")
    rng.shuffle(people)
    layouts = [
        ["0123", "4567", "89ab", "cdef"],
        ["048c", "159d", "26ae", "37bf"],
        ["05af", "14be", "278d", "369c"],
        ["06bd", "17ac", "249f", "358e"],
        ["079e", "168f", "25bc", "34ad"],
    ]
    rng.shuffle(layouts)
    tables = []
    for groups in layouts:
        rng.shuffle(groups)
        tables.extend(["".join(people[int(i, 16)] for i in g) for g in groups])
    pairs = [tuple(sorted(p)) for g in tables for p in itertools.combinations(g, 2)]
    assert len(set(pairs)) == 120
    host = dict.fromkeys(people, 0)

    def assign(n):
        if n == 20:
            return min(host.values()) >= 1
        for p in sorted(tables[n], key=host.__getitem__):
            if host[p] >= 2:
                continue
            host[p] += 1
            if assign(n + 1):
                leaders.append(p)
                return True
            host[p] -= 1
        return False

    leaders = []
    if not assign(0):
        raise ValueError("无法分配主持人")
    leaders.reverse()
    fixed = {}
    blocks = []
    meet = []
    off = []
    for i, group in enumerate(tables):
        day = i // 4 + 1
        if i % 4 in (0, 2):
            fixed[day, rng.choice(group)] = i % 4 + 1
        if i % 4 != 3:
            meet.append((day, *rng.sample(group, 2)))
        for p in rng.sample([p for p in people if p not in group], 3):
            blocks.append((day, i % 4 + 1, p))
        off.extend((day, p) for p in rng.sample([p for p in group if leaders[i] != p], 2))
    names = ["日", "桌", "人"]
    docs = {
        "座位.csv": table([names, *[[d, t, p] for (d, p), t in fixed.items()]]),
        "禁座.csv": table([names, *blocks]),
        "约见.csv": table([["日", "甲", "乙"], *meet]),
        "免主持.csv": table([["日", "人"], *off]),
    }
    prompt = (
        "为16位参加者 A 到 P 排五天圆桌。每天1到4桌，各4人，人人每天恰到一桌。"
        "五天里任意两人必须同桌恰好一次。座位.csv 是必须坐的位置，禁座.csv 是不可坐的位置，"
        "约见.csv 的两人必须在指定日同桌。每桌第一位负责主持，每人五天至少主持一次，最多两次。"
        "免主持.csv 所列的人当天仍要参会但不得主持。交付 salon.csv，表头 日,桌,主持,来宾1,来宾2,来宾3。"
        "日和桌填从1开始的阿拉伯数字，人员填单个大写字母。行顺序、来宾顺序不限。"
    )

    def grade(text):
        rows = parse(text)
        legal = {(str(i // 4 + 1), str(i % 4 + 1)) for i in range(20)}
        seats = {(r[0], r[1]): r[2:] for r in rows[1:] if len(r) == 6 and set(r[2:]) <= set(people)}
        ok = len(rows) == 21 and rows[0] == ["日", "桌", "主持", "来宾1", "来宾2", "来宾3"] and seats.keys() == legal
        valid = {}
        checks = {"交付": ok}
        for d in range(1, 6):
            pos = {p: t for t in range(1, 5) for p in seats.get((str(d), str(t)), [])}
            valid[d] = len(pos) == 16
            checks[f"第{d}天全员"] = valid[d]
            checks[f"第{d}天座位"] = (
                valid[d]
                and all(pos[p] == t for (day, p), t in fixed.items() if day == d)
                and all(pos[p] != t for day, t, p in blocks if day == d)
            )
            checks[f"第{d}天约见"] = valid[d] and all(pos[a] == pos[b] for day, a, b in meet if day == d)
            checks[f"第{d}天免主持"] = valid[d] and all(
                seats[str(d), str(pos[p])][0] != p for day, p in off if day == d
            )
        count = Counter(g[0] for g in seats.values())
        checks["主持均衡"] = ok and all(1 <= count[p] <= 2 for p in people)
        for p in sorted(people):
            others = [q for g in seats.values() if p in g for q in g if q != p]
            checks[f"{p}覆盖"] = len(others) == len(set(others)) == 15
        return checks

    return Problem(prompt, docs, "salon.csv", grade)


def folio(rng: random.Random) -> Problem:
    # 历史档和正本的段落只差状态，保留行尾空格与行内副本。
    rooms = ["北廊", "南廊", "西楼", "东楼", "书院", "画室"]
    ids = rng.sample(range(100, 999), 36)
    info = {}
    for i, k in enumerate(ids):
        info[k] = [
            rooms[i // 6],
            12 + i % 6,
            9 * 60 + 15 * (i % 9),
            rng.choice([30, 40, 45, 55]),
            rng.choice(("甲", "乙", "丙")),
        ]
    frozen = set(rng.sample(ids, 5))
    swaps = []
    for j in range(0, 6, 2):
        swaps.append((ids[6 * j + 3], ids[6 * j + 9]))
        swaps.append((ids[6 * j + 4], ids[6 * j + 10]))
    # 冻结只作用于最终发布，不改变邻场的归属。
    rollback = set(rng.sample(ids, 6))
    signed = {k: rng.choice([-20, 10, 25]) for k in rng.sample(ids, 14)}
    closed = {k for k in rng.sample(ids, 7)}
    tags = [(k, v) for k, v in signed.items()]
    rng.shuffle(tags)

    def clock(m):
        return f"{m // 60:02}:{m % 60:02}"

    def public(values):
        room, d, start, length, kind = values
        return (
            f"**{room}**｜11/{d} {clock(start)}–{clock(start + length)}｜{kind}档｜请于 {clock(start - 20)} 签到。  \n"
        )

    final = {k: v.copy() for k, v in info.items()}
    for a, b in swaps:
        final[a][0], final[b][0] = final[b][0], final[a][0]
    for k, v in final.items():
        room, d, start, length, kind = v
        if room in rooms[:3] and d >= 14:
            v[2] += 35
        if kind == "乙" or room == "东楼":
            v[3] += 15
        if v[2] >= 600:
            v[4] = {"甲": "乙", "乙": "丙", "丙": "甲"}[kind]
        if k in rollback:
            v[2:4] = info[k][2:4]
        v[2] += signed.get(k, 0)
    rng.shuffle(ids)

    def block(k, edition, updated):
        line = public(info[k])
        changed = updated and edition == "现行" and k not in frozen
        new = ("**本场暂缓**  \n" if k in closed else public(final[k])) if changed else line
        return f"## P{k} / {edition}\n\n{new}\n<details>\n<summary>上期快照</summary>\n\n{line}\n</details>\n\n"

    order = list(itertools.product(ids, ("现行", "留样")))
    rng.shuffle(order)

    def render(updated):
        return "# 展讯合订本\n\n" + "".join(block(k, e, updated) for k, e in order) + "<!-- 终 -->\n"

    rules = (
        "执行顺序如下，所有会议都从底稿原信息开始。\n"
        "一、对调表每行的两场只交换场馆，不交换时间或其他资料。以下场馆判断用对调后场馆。\n"
        "二、11月14日起（含）北廊、南廊、西楼开场推迟35分钟。乙档或东楼加时15分钟，重合只加一次。"
        "再将此时开场不早于10:00的场次轮换一档（甲→乙→丙→甲）。\n"
        "三、复原清单所列场次只把开场及持续时长恢复到原稿，场馆与档次保持第二步结果。\n"
        "四、签单中的平移分钟为相对第三步开场的有符号变化，不改持续时长。签到永远在最终开场前20分钟。\n"
        "五、暂缓清单要求整条对外行替换成 **本场暂缓** 后接两个半角空格与原换行。\n"
        "六、冻结场次不发布任何更改，优先于暂缓。冻结不影响其他场次计算。\n"
    )

    def refs(keys):
        return "、".join(f"P{k}" for k in sorted(keys))

    docs = {
        "底稿.md": render(False),
        "总编批示.txt": rules,
        "对调.csv": table([["场次一", "场次二"], *[[f"P{a}", f"P{b}"] for a, b in swaps]]),
        "签单.csv": table([["场次", "平移分钟"], *[[f"P{k}", v] for k, v in tags]]),
        "例外.txt": f"复原 {refs(rollback)}\n暂缓 {refs(closed)}\n冻结 {refs(frozen)}\n",
    }
    prompt = (
        "将底稿.md 按总编批示.txt、对调.csv、签单.csv、例外.txt 修订成 终稿.md。"
        "每场仅允许修改“现行”标题下首个非空行。沿用原格式，结束时刻按最终时长算。"
        "禁止改变段序、标题、留样、折叠块、其余字符及任何行尾空格和换行，保留原始资料。"
    )
    expected = render(True)

    def grade(text):
        return {
            "整稿": text == expected,
            **{f"P{k}": all(text.count(block(k, e, True)) == 1 for e in ("现行", "留样")) for k in ids},
        }

    return Problem(prompt, docs, "终稿.md", grade)


def settlement(rng: random.Random) -> Problem:
    # 截至两个入档点分别重算原始履约月，退款先定位发货行，再按单还原优惠。
    regions = list("ABCD")
    tier = {"A": (1500, 8), "B": (2300, 11), "C": (1700, 13), "D": (800, 5)}
    items = list("UVWXY")
    receipts = []
    lines = {}
    for i in range(52):
        order = f"T{100 + i}"
        channel = regions[i % 4]
        cut = rng.choice([31, 75, 126, 207, 305])
        price_rows = []
        for j in range(1, 1 + i % 4 + 1):
            sku = items[(i + j) % 5]
            qty = rng.randint(1, 5)
            unit = rng.randint(120, 870)
            price_rows.append((sku, qty, unit))
            receipts.append([order, channel, cut, j, sku, qty, unit])
        lines[order] = (channel, cut, price_rows)
    rng.shuffle(receipts)
    events = []
    for j in range(138):
        order = rng.choice(list(lines))
        row = rng.randint(1, len(lines[order][2]))
        minute = rng.randint(1, 100)
        event_id = f"R{j:03}"
        for rev, received in [(1, rng.randint(1, 90)), (2, rng.choice([60, 80, 81, 90, 100, 101]))]:
            events.append(
                [event_id, rev, received, order, row, minute, rng.randint(1, 4), rng.choice(["生效", "生效", "失效"])]
            )
    events.extend(rng.sample(events, 19))
    rng.shuffle(events)
    notes = (
        "所有金额均为整数分。原始明细中单券按单只扣一次。先以每行原价乘数量为权重分摊整单券，"
        "先下取整，再按精确小数余数从大到小、再按数字行号从小到大，逐行各补一分至分完。"
        "该行券额再均摊给各件，余分按件序号从1起每件加一分。每件实收为该件原价减该件券额。\n"
        "退款按入档时点先筛，再按退款号取最大版本，全行替换，重复不叠加，最高版失效不能回看旧版。"
        "两个报表均只计发生分钟不超过90的退款。按发生分钟、退款号顺序处理，"
        "同一行从最后一件向前退，超量部分丢弃。已退件不参与下述任何运算。不要重新分摊券。\n"
        "按单合计留存实收。同一单的服务费先对留存实收乘渠道百分比，四舍五入到分（恰半向上），"
        "非空订单最低35分。若该单留存实收严格小于渠道门槛，另收119分配送费。全退订单两费均零。"
        "渠道应结=留存实收-服务费-配送费。允许负数。\n"
    )
    docs = {
        "原始.csv": table([["单", "渠道", "单券", "行", "货", "件数", "单件原价"], *receipts]),
        "退款.csv": table([["退款号", "版本", "入档分钟", "单", "行", "发生分钟", "件数", "状态"], *events]),
        "费率.csv": table([["渠道", "配送门槛", "服务百分比"], *[[k, *v] for k, v in tier.items()]]),
        "口径.txt": notes,
    }
    header = ["截点", "渠道", "非空单数", "保留件数", "留存实收", "服务费", "配送费", "应结", "退尽行数"]
    prompt = (
        "请从原始.csv、退款.csv、费率.csv、口径.txt 重建两个入档截点80和100的渠道结算。"
        "截点含等号，截点仅影响退款可见版本，发生分钟上限见口径。退尽行数指原始行中所有件均已退掉的行数，含全退订单的行。"
        "交付 settlement.csv，每个截点每个渠道一行，不加合计，按截点数值再按渠道升序，"
        "所有数值写普通十进制整数，表头为" + ",".join(header) + "。"
    )

    def compute(cutoff):
        live = {}
        for rid, rev, stamp, order, j, when, n, status in events:
            if stamp <= cutoff and (rid not in live or rev > live[rid][0]):
                live[rid] = (rev, order, j, when, n, status)
        # 只要求最终留存量。多笔同向退款与按顺序饱和扣减等价。
        returns = Counter()
        for rev, order, j, when, n, status in live.values():
            if when <= 90 and status == "生效":
                returns[order, j] += n
        results = {ch: [0] * 7 for ch in regions}
        for order, (ch, coupon, group) in lines.items():
            weights = [qty * price for _, qty, price in group]
            total = sum(weights)
            shares = [coupon * w // total for w in weights]
            earliest = sorted(range(len(group)), key=lambda i: (-(coupon * weights[i] % total), i))
            for i in earliest[: coupon - sum(shares)]:
                shares[i] += 1
            keep = money = empty = 0
            for j, ((_, qty, price), amt) in enumerate(zip(group, shares, strict=True), 1):
                n = max(0, qty - returns[order, j])
                keep += n
                empty += int(n == 0)
                money += n * (price - amt // qty) - min(amt % qty, n)
            threshold, pct = tier[ch]
            fee = max(35, (money * pct + 50) // 100) if keep else 0
            delivery = 119 if keep and money < threshold else 0
            for i, v in enumerate([int(keep > 0), keep, money, fee, delivery, money - fee - delivery, empty]):
                results[ch][i] += v
        return [[str(cutoff), ch, *map(str, v)] for ch, v in results.items()]

    expected = compute(80) + compute(100)

    def grade(text):
        rows = parse(text)
        checks = {
            "列与顺序": rows[:1] == [header]
            and [r[:2] for r in rows[1:]] == [r[:2] for r in expected]
            and all(len(r) == len(header) for r in rows)
        }
        for e in expected:
            found = [r for r in rows[1:] if r[:2] == e[:2]]
            for j in range(2, len(e)):
                checks[f"{e[0]}/{e[1]}/{header[j]}"] = len(found) == 1 and found[0][j : j + 1] == [e[j]]
        return checks

    return Problem(prompt, docs, "settlement.csv", grade)


def signals(rng: random.Random) -> Problem:
    # 每条陈述是两个事件间的闭区间。允许事实组合随世界变化，不能把各时钟独立取极值再组合。
    devices = "ABCDE"
    truth = {k: rng.randint(-4, 4) for k in devices}
    shown = {}
    for i in range(25):
        sensor = devices[i % 5]
        shown[f"E{i + 1:02}"] = (sensor, 100 + rng.randrange(19) + truth[sensor])
    evidence = []
    names = list(shown)
    for i in range(17):
        u, v = rng.sample(names, 2)
        a, t = shown[u]
        b, s = shown[v]
        delta = s - truth[b] - t + truth[a]
        lo = delta - rng.randrange(2, 7)
        hi = delta + rng.randrange(2, 7)
        if i in (0, 5, 12):
            lo, hi = delta + 2, delta + 6
        evidence.append((u, v, lo, hi))
    rng.shuffle(evidence)
    tests = [
        (a, b)
        for a, b in itertools.combinations(names, 2)
        if shown[a][0] != shown[b][0] and abs(shown[a][1] - shown[b][1]) <= 6
    ]
    rng.shuffle(tests)
    tests = tests[:18]
    cols = ["对照号", "前", "后", "最短", "最长", "严格先于数", "同时数", "严格晚于数", "最优校时", "最坏余量"]
    doc = {
        "事件.csv": table([["事件", "钟", "读数"], *[[k, *v] for k, v in shown.items()]]),
        "证词.csv": table([["前", "后", "下限", "上限"], *evidence]),
        "待查.csv": table([["对照号", "前", "后"], *[[f"Q{i:02}", *v] for i, v in enumerate(tests, 1)]]),
        "校时.txt": (
            "每个钟整场只有一个固定偏差，单位分钟，各自独立在 -6 至 +6 的整数中取值，端点有效。"
            "读数 = 真时刻 + 偏差。不设参考钟。每种五钟偏差组合计一种可能，即使相对差相同也不合并。\n"
            "17条证词恰有3条错误。每条说的是 后事件真时刻减前事件真时刻 落在闭区间内，"
            "允许负值，前、后只是列名。没有额外先后约束。不得假设错误的是哪三条。\n"
            "每一项待查都可以单独向一个钟查询真实偏差。按该钟偏差的每个可能回复将世界分组。"
            "一个分组的余量为组内不同真时差值的个数，不是世界个数或区间宽度。"
            "选择最大余量最小的钟，平手按 A 到 E 取最靠前的。每项独立选择，均使用全部证词。\n"
        ),
    }
    prompt = (
        "用校时.txt 和三张 CSV 重建展馆活动记录。输出 signals.csv，按待查.csv 原顺序，表头为"
        + ",".join(cols)
        + "。最短和最长分别填后减前的最小与最大真实分钟差。三种计数是前事件严格先于、同时、严格晚于后事件的世界数。"
        "最优校时只填一个钟字母，最坏余量按说明。所有数字写普通整数。"
    )

    def worlds():
        for values in itertools.product(range(-6, 7), repeat=5):
            bias = dict(zip(devices, values, strict=True))
            misses = 0
            for u, v, lo, hi in evidence:
                a, t = shown[u]
                b, s = shown[v]
                if not lo <= s - t + bias[a] - bias[b] <= hi:
                    misses += 1
                    if misses > 3:
                        break
            if misses == 3:
                yield bias

    feasible = list(worlds())
    expected = []
    for i, (u, v) in enumerate(tests, 1):
        a, t = shown[u]
        b, s = shown[v]
        gaps = [s - t + w[a] - w[b] for w in feasible]

        def quality(k):
            buckets = {}
            for w, gap in zip(feasible, gaps, strict=True):
                buckets.setdefault(w[k], set()).add(gap)
            return max(map(len, buckets.values())), k

        worst, sensor = min(map(quality, devices))
        expected.append(
            [
                f"Q{i:02}",
                u,
                v,
                *map(
                    str,
                    (
                        min(gaps),
                        max(gaps),
                        sum(g > 0 for g in gaps),
                        gaps.count(0),
                        sum(g < 0 for g in gaps),
                        sensor,
                        worst,
                    ),
                ),
            ]
        )

    def grade(text):
        rows = parse(text)
        checks = {
            "列与顺序": rows[:1] == [cols]
            and [r[:3] for r in rows[1:]] == [r[:3] for r in expected]
            and all(len(r) == 10 for r in rows)
        }
        for e in expected:
            found = [r for r in rows[1:] if r[:3] == e[:3]]
            for k, part in [("范围", slice(3, 5)), ("计数", slice(5, 8)), ("追问", slice(8, 10))]:
                checks[e[0] + k] = len(found) == 1 and found[0][part] == e[part]
        return checks

    return Problem(prompt, doc, "signals.csv", grade)


def digest(rng: random.Random) -> Problem:
    events = [
        ("木刻", "Woodcut"),
        ("泥塑", "Clay Art"),
        ("手织", "Weaving"),
        ("剪纸", "Paper Cutting"),
        ("草编", "Straw Art"),
        ("蓝染", "Indigo Dyeing"),
        ("版画", "Printmaking"),
        ("折纸", "Origami"),
        ("插花", "Flower Design"),
        ("拓印", "Rubbing"),
        ("刺绣", "Embroidery"),
        ("陶艺", "Pottery"),
    ]
    sites = [("松风厅", "Pine Hall"), ("图书馆", "Library"), ("云杉室", "Spruce Room"), ("春水阁", "Spring House")]
    rng.shuffle(events)
    keys = rng.sample(range(100, 999), 12)
    start = datetime(2027, 3, 7, 23, 30)
    signup = [("现场登记", "register on site"), ("提前预约", "reserve ahead"), ("凭票入场", "bring your ticket")]
    schedule = []
    notices = []
    expected = {}
    for i, (title, en) in enumerate(events):
        key = f"W{keys[i]}"
        time = start + timedelta(days=i, minutes=rng.choice([5, 15, 30, 40, 65]))
        venue = rng.randrange(4)
        mode = rng.randrange(3)
        schedule.append([key, title, en, time.strftime("%m-%d %H:%M"), venue, mode])
        ref = f"A{rng.randrange(1000, 9000)}"
        move = rng.choice([-45, 35, 75])
        nextsite = (venue + 1) % 4
        nextmode = (mode + 1) % 3
        extra = f"签发 {ref} · {key} 的开场{'推迟' if move > 0 else '提前'}{abs(move)}分钟"
        time += timedelta(minutes=move)
        if i % 2 == 0:
            extra += f"，改至馆{nextsite}"
            venue = nextsite
        if i % 3 == 0:
            extra += f"，改按方式{nextmode}"
            mode = nextmode
        notices.append(extra + "。")
        notices.append(f"未签 {ref}X · {key} 提议停办。内部联系号 ZK{keys[i]}。")
        # 第二批只恢复明确点名的原始字段。
        if i % 4 in (0, 1):
            patch = f"B{rng.randrange(1000, 9000)}"
            if i % 4 == 0:
                notices.append(f"签发 {patch} · {key} 仅将开场恢复到初稿，其余沿用。")
                time -= timedelta(minutes=move)
            else:
                notices.append(f"签发 {patch} · {key} 只把入场改成方式{nextmode}。")
                mode = nextmode
            ref = patch
        expected[key] = (title, en, time, venue, mode, ref)
    rng.shuffle(notices)
    docs = {
        "初稿.csv": table([["代号", "中文名", "英文名", "当地开场", "馆", "方式"], *schedule]),
        "修订.txt": "\n".join(notices) + "\n",
        "词库.csv": table(
            [
                ["类别", "编号", "中文", "英文"],
                *[["馆", i, *x] for i, x in enumerate(sites)],
                *[["方式", i, *x] for i, x in enumerate(signup)],
            ]
        ),
    }
    prompt = (
        "将初稿.csv、修订.txt、词库.csv 整理成12条可发布的中英双语活动通知，供编辑系统导入。只用已签发修订，"
        "同场 A 先于 B，部分修订仅覆盖点名字段。当地固定为 UTC+8，入场在开场前25分钟。"
        "交付 digest.csv，表头 代号,中文通知,英文通知,末次依据。按最终开场时间升序，同刻按代号升序，"
        "末列填该场最后签发的修订单号。中英文通知各自为单行，完整原样包含本语言的活动名、馆名和入场方式，英文大小写不限。"
        "中文须写“当地时间”，英文须写“UTC”并换算到 UTC。每版都按入场再开场的顺序完整写出两个时间，均严格用 MM-DD HH:MM。"
        "中文每条55至70个字符（空格标点计入），英文每条26至36词（按空白切分）。"
        "每条中文正文首二字互不相同，每条英文正文首词互不相同（仅比英文字母，忽略大小写）。"
        "正文不能出现活动代号、内部号、修订单号、停办传言或其他场馆与入场方式。"
    )

    def grade(text):
        rows = parse(text)
        order = sorted(expected, key=lambda k: (expected[k][2], k))
        checks = {
            "清单": rows[:1] == [["代号", "中文通知", "英文通知", "末次依据"]]
            and [r[:1] for r in rows[1:]] == [[k] for k in order]
            and all(len(r) == 4 for r in rows)
        }
        begins = []
        first = []
        for k, (title, en, t, v, m, ref) in expected.items():
            found = [r for r in rows[1:] if len(r) == 4 and r[0] == k]
            zh, eng, cite = found[0][1:] if len(found) == 1 else ("", "", "")
            begins.append(zh.strip()[:2])
            word = re.search("[a-z]+", eng.lower())
            first.append(word[0] if word else "")
            checks[k + "依据"] = cite == ref
            checks[k + "长度"] = (
                55 <= len(zh) <= 70
                and 26 <= len(eng.split()) <= 36
                and len(zh.splitlines()) == len(eng.splitlines()) == 1
            )
            checks[k + "公开范围"] = not re.search(r"ZK\d|[AB]\d{4}|W\d{3}|停办|取消|cancel", zh + eng, re.I) and bool(
                zh and eng
            )
            for lang, (body, name, zone) in enumerate([(zh, title, "当地时间"), (eng, en, "UTC")]):
                body = body.lower()
                times = [(t - timedelta(hours=8 * lang, minutes=x)).strftime("%m-%d %H:%M") for x in (25, 0)]
                checks[k + zone] = all(x.lower() in body for x in (name, zone, sites[v][lang], signup[m][lang])) and (
                    re.findall(r"\d\d-\d\d \d\d:\d\d", body) == times
                    and all(
                        x[lang].lower() not in body
                        for glossary, idx in [(sites, v), (signup, m)]
                        for j, x in enumerate(glossary)
                        if idx != j
                    )
                )
        checks["中文不重复"] = all(begins) and len(set(begins)) == 12
        checks["英文不重复"] = all(first) and len(set(first)) == 12
        return checks

    return Problem(prompt, docs, "digest.csv", grade)


def hubs(rng: random.Random) -> Problem:
    # 一个方案指定四个常设点，另有一个备用点。求解器复用相同开点集合的不可拆分分配。
    from functools import cache

    sites = list("ABCDEFGHIJKL")
    limits = {s: rng.randint(6, 10) for s in sites}
    prices = {s: rng.randint(15, 35) for s in sites}
    teams = [
        (f"T{i + 1:02}", rng.randint(2, 5), rng.randint(4, 23), "".join(sorted(rng.sample(sites, rng.randint(3, 6)))))
        for i in range(13)
    ]
    budget = 119

    def cost(opened, spare):
        return sum(prices[s] for s in opened) + (prices[spare] + 1) // 2

    def valid(opened, spare):
        return (
            len(opened) == 4
            and spare in sites
            and spare not in opened
            and opened <= set(sites)
            and cost(opened, spare) <= budget
            and not {"A", "C"} <= opened
            and bool(opened & set("BKL"))
        )

    @cache
    def optimum(available):
        active = sorted(available)
        groups = sorted(teams, key=lambda t: len(available.intersection(t[3])))

        @cache
        def search(idx, capacity):
            if idx == len(groups):
                return 0
            key, qty, points, choices = groups[idx]
            best = search(idx + 1, capacity)
            for i, site in enumerate(active):
                if site in choices and capacity[i] >= qty:
                    reduced = capacity[:i] + (capacity[i] - qty,) + capacity[i + 1 :]
                    best = max(best, points + search(idx + 1, reduced))
            return best

        value = search(0, tuple(limits[s] for s in active))
        search.cache_clear()
        return value

    def quality(opened, spare):
        fallback = [optimum(opened - {s} | {spare}) for s in opened]
        return min(fallback), optimum(opened), sum(fallback), -cost(opened, spare)

    best = max(
        quality(frozenset(group), spare)
        for group in itertools.combinations(sites, 4)
        for spare in sites
        if valid(set(group), spare)
    )
    docs = {
        "站点.csv": table([["站", "容量", "全价"], *[[s, limits[s], prices[s]] for s in sites]]),
        "社团.csv": table([["团", "人数", "价值", "可去站"], *teams]),
        "合同.txt": (
            "预订四个不同的常设站和一个不同的备用站。常设按全价，备用按其全价的一半向上取整，"
            f"五站预订费之和不超过{budget}。A与C不能同时是常设，且B、K、L至少一个是常设。"
            "这两项仅在预订时针对四个常设验收，故障切换后不受限。故障不改变预订费用。\n"
            "正常仅开四个常设；任一常设故障就关闭该站、启用备用，其他常设照常。"
            "五种场景可以各自从零分配。每团在一个场景中要么整团去一家允许的站，要么整团不接待。"
            "不能拆分或超容量。场景得分是接待的团价值之和，价值不乘人数。\n"
            "每个场景的分配都要最大化该场景得分。再按下列优先级选全局最佳预订，前项打平才比下一项。"
            "最大化四个故障得分中的最小值，最大化正常得分，最大化四个故障得分之和，最小化预订费。仍同分任选。\n"
        ),
    }
    header = ["常设", "备用", "故障", "费用", "得分", *[t[0] for t in teams]]
    prompt = (
        "根据站点.csv、社团.csv 和合同.txt 给出最优预订和五套分配。交付 hubs.csv，表头为"
        + ",".join(header)
        + "。每行对应一个场景，首两列和总预订费用五行重复。常设列为升序连写的四个大写字母，备用为单个字母。"
        "首行数据的故障列写 - 表示正常，之后按故障站字母升序各一行。费用和得分写十进制整数。"
        "最后13列按团号填实际接待站单个字母，不接待写 -。"
    )

    def grade(text):
        rows = parse(text)
        checks = {"结构": rows[:1] == [header] and len(rows) == 6 and all(len(r) == len(header) for r in rows)}
        first = rows[1] if len(rows) > 1 and len(rows[1]) >= 2 else ["", ""]
        selection, backup = first[:2]
        opened = frozenset(selection)
        ok = valid(opened, backup) and selection == "".join(sorted(opened))
        checks["预订"] = ok
        metric = quality(opened, backup) if ok else (0, 0, 0, 0)
        for idx, key in enumerate(["最坏", "正常", "合计", "成本"], 1):
            checks[key] = ok and metric[:idx] == best[:idx]
        for i in range(5):
            row = rows[i + 1] if len(rows) > i + 1 else []
            outage = ("-" + selection)[i : i + 1]
            active = opened if i == 0 else opened - {outage} | {backup}
            consistent = ok and len(row) == len(header) and row[:4] == [selection, backup, outage, str(-metric[-1])]
            value = 0
            load = Counter()
            fits = consistent
            for site, (_, qty, pts, choices) in zip(row[5:], teams):
                if site != "-":
                    if site not in active or site not in choices:
                        fits = False
                    value += pts
                    load[site] += qty
            fits = fits and all(q <= limits.get(k, 0) for k, q in load.items())
            checks[f"{i}可执行"] = fits
            checks[f"{i}得分"] = fits and row[4] == str(value)
            checks[f"{i}分配最优"] = fits and value == optimum(active)
        return checks

    return Problem(prompt, docs, "hubs.csv", grade)


def permissions(rng: random.Random) -> Problem:
    # 每条真实意向单独标注作用范围。空格表示不覆盖已有决定，问号表示明确撤回到待定。
    notes = [
        ("三个去处我全都同意。", "+++"),
        ("纸刊没问题。官网和电台都别上。", "+--"),
        ("印出来就算了，另外两个渠道随你们用。", "-++"),
        ("纸刊和官网都同意。广播还没想好，先不表态。", "++ "),
        ("官网展示的事我不反对，明确同意。其他两件照旧。", " + "),
        ("广播我就不参加了，也别上官网。印刷的事情不变。", " --"),
        ("这次只给电台用，另外两个一概不同意。", "--+"),
        ("先把关于印刷的决定撤掉，恢复待定，剩下的不动。", "?  "),
        ("我撤回对官网和广播的决定，等我重新确认。", " ??"),
        ("我不是说不要印，我是明确同意印。", "+  "),
        ("我没说同意上官网。此刻明确回复，禁止上线。", " - "),
        ("请继续沿用上一次答复，不做新决定。", "   "),
        ("假如能把标题换掉，我就可以同意三个渠道。", "   "),
        ("请问要是不允许广播，会影响印刷吗？", "   "),
        ("你上次转述的‘三个都行’不是我的话。这次只决定纸刊，拒绝。", "-  "),
        ("纸刊我不作决定，余下两个渠道均同意。", " ++"),
        ("只谈电台。这次不用再等了，播吧。", "  +"),
        ("纸刊先恢复待定，广播我不同意，官网倒是可以发。", "?+-"),
        ("三个全部撤回，不再保留任何决定，等通知。", "???"),
        ("别理解成我不愿在电台播。我现在明确同意播，官网不要发。", " -+"),
        ("官网以外的两个都不要用，官网已有决定照旧。", "- -"),
        ("前面那句‘可以在电台播’只是引用。我的意见是不准播。", "  -"),
        ("三个渠道无一例外，都不接受。", "---"),
        ("纸刊与广播均可。网页先前的意见作废，恢复待定。", "+?+"),
    ]
    works = sorted(f"M{x}" for x in rng.sample(range(100, 999), 18))
    refs = iter(rng.sample(range(1000, 9999), len(works) * 10))
    channels = ["纸刊", "官网", "电台"]
    logs = []
    answers = {}
    for i, work in enumerate(works):
        states = {role: [("?", "-")] * 3 for role in ("作者", "策展")}
        for day in range(1, 11):
            role = "作者" if day % 2 else "策展"
            actor = "助理" if (i + day) % 9 == 0 else role
            active = (i + day * 2) % 11 != 1
            date = day + 3 if day % 4 == 0 else day
            note, updates = rng.choice(notes[:7] if day <= 2 else notes[7:])
            ref = f"M{next(refs)}"
            logs.append(
                f"{ref}｜作品{work}｜{actor}｜发信4月{day}日｜生效4月{date}日｜{'确认' if active else '草拟'}\n{note}\n"
            )
            if actor == role and active and date <= 10:
                for j, mark in enumerate(updates):
                    if mark != " ":
                        states[role][j] = (mark, ref)
        for j, channel in enumerate(channels):
            (au, x), (cu, y) = states["作者"][j], states["策展"][j]
            status = "停用" if "-" in (au, cu) else "可用" if au == cu == "+" else "待定"
            answers[work, channel] = [work, channel, status, x, y]
    rng.shuffle(logs)
    docs = {f"信件{j + 1}.txt": "\n".join(logs[j::5]) for j in range(5)}
    docs["规则.txt"] = (
        "只看截至4月10日（含）生效的确认件，助理无权表态。先排除未生效或草拟，再按发信日先后，"
        "按作品、渠道、身份分别更新。印刷指纸刊，网页、上线指官网，广播指电台。\n"
        "明确同意或禁止则覆盖，明确撤回至待定也覆盖。即使内容相同，新做出的明确决定也更新证据号。"
        "提问、引用、假设、保留原意见、未表态、只讨论别的渠道不改变状态与依据。默认待定，未曾决定的依据填 -。\n"
        "作者与策展任一禁止即停用，双方都同意才可用，其余待定。每个渠道必须同时列出双方各自末次有效决定的信件号，"
        "即使另一方已有否决权也不能省略。注意区分作品号和信件号。\n"
    )
    header = ["作品", "渠道", "结论", "作者依据", "策展依据"]
    prompt = (
        "请审核展览18件作品的三渠道使用意向。资料是五份信件 txt 和规则.txt。"
        "交付 permissions.csv，表头为" + ",".join(header) + "。作品按编号升序，"
        "每件固定三行，按纸刊、官网、电台排序。结论和依据严格按规则填写。"
    )

    def grade(text):
        rows = parse(text)
        # 信件用“作品”标明编号的类型，题面允许保留原字段或只写编号。仅在作品列识别这一个前缀。
        for row in rows[1:]:
            if row:
                row[0] = row[0].removeprefix("作品")
        checks = {
            "清单": rows[:1] == [header]
            and [r[:2] for r in rows[1:]] == [list(k) for k in answers]
            and all(len(r) == 5 for r in rows)
        }
        for key, e in answers.items():
            group = [r for r in rows[1:] if tuple(r[:2]) == key]
            for j in range(2, 5):
                checks["/".join((*key, header[j]))] = len(group) == 1 and group[0][j : j + 1] == e[j : j + 1]
        return checks

    return Problem(prompt, docs, "permissions.csv", grade)


def shortlist(rng: random.Random) -> Problem:
    # 读书会选书。按原票分别保留分数权重，禁止把排位不同的转移票合并。
    books = "ABCDEFGH"
    rows = []
    for i in range(90):
        order = rng.sample(books, rng.randrange(3, 9))
        if i % 4 == 0:
            order = ["B", *[b for b in order if b != "B"]]
        if i % 11 == 0:
            order.insert(2, order[0])
        weight = rng.randint(1, 7)
        rows.append([f"V{i:03}", weight, "".join(order)])
    rng.shuffle(rows)
    blocked = ["无", *books]
    rng.shuffle(blocked)
    docs = {
        "选票.csv": table([["票号", "份数", "顺序"], *rows]),
        "场景.txt": "\n".join(f"S{i} 事先下架 {v}" for i, v in enumerate(blocked, 1)) + "\n",
        "评选.txt": (
            "各场景完全独立。每个票号的初始权重是份数，偏好从左到右，同一本重复出现只留首次。"
            "下架书先移除，其余书初始在选。选三本，固定门槛为所有初始份数之和除以四后下取整再加一。\n"
            "每轮先把每张票的剩余权重投给偏好中第一本仍在选的书。没有可投书的权重计入本轮耗尽，"
            "此前锁定的权重不属于耗尽。记录本轮分数后行动。若在选数等于剩余名额，直接按本轮得分从高到低全部入选，"
            "同分按字母小者先。此时不另开轮次，余下每本的当选分就是本轮得分。\n"
            "否则，若有达到门槛者，仅得分最高的一本入选。把投给该书的每张票当前权重乘以"
            "（该书本轮得分减门槛）除以该书本轮得分，余下部分锁定。未达门槛则只淘汰得分最低的一本，投给它的权重全额保留。"
            "入选或淘汰立即退出在选集合。选满三本立刻停止，无需计算下一轮。\n"
            "除直接入选规则外，当轮同分时回看上一轮分数，仍同分就逐轮向前比至首轮。"
            "入选始终取高，淘汰始终取低。若所有轮都同分，入选字母小者先，淘汰字母大者先。"
            "必须全程精确分数，不能中途舍入。\n"
        ),
    }
    header = [
        "场景",
        "轮数",
        "入选顺序",
        "淘汰顺序",
        "首本当选分",
        "次本当选分",
        "第三本当选分",
        "末轮耗尽",
        "末轮在选总分",
    ]
    prompt = (
        "整理读书会的三本书短名单。根据选票.csv、场景.txt、评选.txt 对所有场景独立计算，"
        "交付 shortlist.csv，每个场景一行，按场景编号升序，表头为"
        + ",".join(header)
        + "。顺序列均按实际行动先后将书的字母连写，下架不算淘汰。末轮两项都在该轮行动前统计。"
        "轮数写整数，末五列都写最简分数，分母为1时只写整数。"
    )

    def solve(exclude):
        voters = [(Fraction(n), rank) for _, n, rank in rows]
        quota = sum(n for _, n, _ in rows) // 4 + 1
        active = set(books) - {exclude}
        history = []
        elected = []
        scores = []
        dropped = []
        while True:
            owners = [next((b for b in rank if b in active), None) for _, rank in voters]
            tallies = Counter()
            for b, (amount, _) in zip(owners, voters, strict=True):
                tallies[b] += amount
            history.append(tallies)
            order = sorted(active, key=lambda b: (*[-t[b] for t in reversed(history)], b))
            total = sum(tallies[b] for b in active)
            if len(order) == 3 - len(elected):
                elected.extend(order)
                scores.extend(tallies[b] for b in order)
                break
            if tallies[order[0]] >= quota:
                chosen = order[0]
                elected.append(chosen)
                scores.append(tallies[chosen])
                ratio = 1 - quota / tallies[chosen]
                voters = [(n * ratio if b == chosen else n, rank) for b, (n, rank) in zip(owners, voters, strict=True)]
            else:
                chosen = order[-1]
                dropped.append(chosen)
            active.remove(chosen)
            if len(elected) == 3:
                break
        return [
            str(len(history)),
            "".join(elected),
            "".join(dropped),
            *map(str, scores),
            str(tallies[None]),
            str(total),
        ]

    expected = [[f"S{i}", *solve(b)] for i, b in enumerate(blocked, 1)]

    def grade(text):
        results = parse(text)
        checks = {
            "结构": results[:1] == [header]
            and [r[:1] for r in results[1:]] == [e[:1] for e in expected]
            and all(len(r) == 9 for r in results)
        }
        for e in expected:
            found = [r for r in results[1:] if r[:1] == e[:1]]
            for j in range(1, len(e)):
                checks[f"{e[0]}/{header[j]}"] = len(found) == 1 and found[0][j : j + 1] == e[j : j + 1]
        return checks

    return Problem(prompt, docs, "shortlist.csv", grade)


def board(rng: random.Random) -> Problem:
    # 输入只有日常语言。外部台账按每份已签通知的生效顺序记录字段来源。
    names = list("甲乙丙丁戊己庚辛壬癸子丑")
    rooms = ["湖厅", "林厅", "山厅", "溪厅"]
    leaders = ["方", "应", "陈", "丁", "许", "高"]

    def fmt(minutes):
        return f"{minutes // 60:02}:{minutes % 60:02}"

    headings = ["组", "场馆", "带队", "集合", "时长", "人数"]
    initial = {
        n: [rooms[i % 4], leaders[i % 6], 510 + 15 * (i % 9), 30 + 10 * (i % 4), 12 + i] for i, n in enumerate(names)
    }
    # 打乱映射关系，题面中的组号固定。
    values = list(initial.values())
    rng.shuffle(values)
    initial = dict(zip(names, values, strict=True))

    def record(n, v):
        return [n, v[0], v[1], fmt(v[2]), *v[3:]]

    live = {n: v.copy() for n, v in initial.items()}
    source = {n: ["原"] * 5 for n in names}
    memos = []
    refs = iter(rng.sample(range(100, 999), 30))

    def issue(note, signed=True):
        nonlocal before, ref
        ref = f"J{next(refs)}"
        before = {n: v.copy() for n, v in live.items()}
        memos.append(f"第{len(memos) + 1}号 · {ref} · {'签发' if signed else '草案'}\n{note}\n")

    def put(n, j, value):
        if live[n][j] != value:
            live[n][j] = value
            source[n][j] = ref

    ref = ""
    before = {}
    issue("甲、丁、辛三组换馆。甲去丁的馆，丁去辛的馆，辛去甲的馆。三组集合都推迟二十分钟。")
    for n, m in zip("甲丁辛", "丁辛甲", strict=True):
        put(n, 0, before[m][0])
        put(n, 2, before[n][2] + 20)
    issue("以目前的馆为准。湖厅或溪厅且至少十六人的组都分出三人给子组，子组自己不分出。分出者的活动缩短十分钟。")
    for n, (room, _, _, _, qty) in before.items():
        if room in ("湖厅", "溪厅") and qty >= 16 and n != "子":
            put(n, 4, qty - 3)
            put("子", 4, live["子"][4] + 3)
            put(n, 3, before[n][3] - 10)
    issue("因接驳临时改线，所有组一律恢复到原来的馆和原集合时间。", False)
    issue("丙组与当前人数最多的其他组互换领队和活动时长。同号不分先后，并列取初表靠前的。两组各补两位新人。")
    other = max((n for n in names if n != "丙"), key=lambda n: before[n][4])
    for n, m in [("丙", other), (other, "丙")]:
        for j in (1, 3):
            put(n, j, before[m][j])
        put(n, 4, before[n][4] + 2)
    issue("仍由初表那位领队带队，且现在的活动结束晚于十点的组，集合提前一刻钟，时长增加一刻钟。结束按集合加时长算。")
    for n, (_, lead, start, length, _) in before.items():
        if lead == initial[n][1] and start + length > 600:
            put(n, 2, start - 15)
            put(n, 3, length + 15)
    saved = {n: v.copy() for n, v in live.items()}
    issue("第一号通知涉及的三组，仅把场馆恢复到初表。其余各组，原先在林厅的都改去溪厅。")
    for n in names:
        if n in "甲丁辛":
            put(n, 0, initial[n][0])
        elif initial[n][0] == "林厅":
            put(n, 0, "溪厅")
    issue("原先分出三人的那些组，现在各从子组拿回两人，不改活动时长。此处“原先”特指第二号通知实际分出者。")
    for n, v in saved.items():
        if v[0] in ("湖厅", "溪厅") and initial[n][4] >= 16 and n != "子":
            put(n, 4, v[4] + 2)
            put("子", 4, live["子"][4] - 2)
    issue(
        "除庚组外，当前由方或高带队的统一跟庚组同时集合。若庚本身也由其中一位带队，则庚单独推迟半小时。仍按本通知前的庚组时间对齐其他组。"
    )
    for n, v in before.items():
        if v[1] in ("方", "高"):
            put(n, 2, before["庚"][2] + (30 if n == "庚" else 0))
    issue("丙和庚的一切都恢复到初表，其他组人数翻倍。", False)
    issue(
        "乙、戊、癸只撤掉第五号通知以后对集合及人数的调整，回到第五号刚执行完的数值。其他字段不回退，也不联动别的组。"
    )
    for n in "乙戊癸":
        for j in (2, 4):
            put(n, j, saved[n][j])
    issue(
        "各馆分别挑当前人数最少的一组加派四人，并将带队人改成应。同馆并列时，优先当前集合更晚者，再并列取初表靠后的。"
    )
    for room in rooms:
        group = [n for n in names if before[n][0] == room]
        if group:
            n = min(group, key=lambda n: (before[n][4], -before[n][2], -names.index(n)))
            put(n, 4, before[n][4] + 4)
            put(n, 1, "应")
    issue(
        "己组和壬组的集合时刻交换，但谁也不要早于九点整，交换后过早的改到九点。互换前时长较长的那组缩短五分钟，相等则都不缩。"
    )
    for n, m in [("己", "壬"), ("壬", "己")]:
        put(n, 2, max(before[m][2], 540))
        if before[n][3] > before[m][3]:
            put(n, 3, before[n][3] - 5)
    issue(
        "按目前情况，若一位领队同时带多组，按集合时间由早到晚，平手按初表顺序，只保留第一组归他。其余组带队人记为待派，时长与人数保持不变。"
    )
    for leader in leaders:
        group = [n for n in names if before[n][1] == leader]
        for n in sorted(group, key=lambda n: before[n][2])[1:]:
            put(n, 1, "待派")
    issue("目前需要待派的组，凡人数比初表少或目前与初表不同馆的，时长改为四十分钟。其余待派组集合统一推迟十分钟。")
    for n, v in before.items():
        if v[1] == "待派":
            if v[4] < initial[n][4] or v[0] != initial[n][0]:
                put(n, 3, 40)
            else:
                put(n, 2, v[2] + 10)
    rng.shuffle(memos)
    inputs = {f"通知{i + 1}.txt": "\n".join(memos[i::4]) for i in range(4)}
    inputs["初表.csv"] = table([headings, *[record(n, initial[n]) for n in names]])
    cols = headings + [h + "来源" for h in headings[1:]]
    prompt = (
        "请接手出行总表，依据初表.csv 和四份通知 txt 还原最后版本。通知打乱了，按第几号升序执行，仅签发生效。"
        "同号的所有条件判断和取数使用该号执行前的状态，涉及多笔人数收付则合计，除非明确说初表或其他时点。"
        "原先、原来均指初表，领队即带队。时间都在同一天，时长以分钟计。各组相互独立，不要自行修正未要求处理的安排。"
        "交付 board.csv，沿用初表行序和值格式，表头为" + ",".join(cols) + "。"
        "来源填最后一次实际改变该字段值的通知 J 编号，未变过填“原”字。恢复旧值若改变了当前值，记恢复通知。"
        "新旧相同则沿用旧来源。"
    )

    def grade(text):
        rows = parse(text)
        checks = {
            "顺序与字段": rows[:1] == [cols]
            and [r[:1] for r in rows[1:]] == [[k] for k in names]
            and all(len(r) == 11 for r in rows)
        }
        for n in names:
            expected = [*map(str, record(n, live[n])), *source[n]]
            found = [r for r in rows[1:] if r[:1] == [n]]
            for j in range(1, len(cols)):
                checks[f"{n}/{cols[j]}"] = len(found) == 1 and found[0][j : j + 1] == [expected[j]]
        return checks

    return Problem(prompt, inputs, "board.csv", grade)


def waitlist(rng: random.Random) -> Problem:
    # 按每个自然分钟推进，连没有输入事件的过期时刻也要处理。
    cases = [f"G{i:02}" for i in range(1, 33)]
    halls = "ABC"
    limits = {"A": 13, "B": 16, "C": 11}
    events = []
    refs = iter(rng.sample(range(10000, 99999), 800))

    def add(t, group, kind):
        new = kind in ("报名", "改报")
        n = rng.randrange(2, 7) if new else 0
        order = "".join(rng.sample(halls, rng.randint(1, 3))) if new else "-"
        events.append([t, f"R{next(refs)}", group, kind, n, order])

    for i, group in enumerate(cases):
        add(i // 5, group, "报名")
    for t in range(1, 61):
        for g in rng.sample(cases, 4):
            add(t, g, rng.choice(["确认", "确认", "取消", "改报", "报名", "报名"]))
    events.sort()
    packets = events + rng.sample(events, 42)
    rng.shuffle(packets)
    header = ["分钟", "请求", "家庭", "动作", "人数", "志愿"]
    docs = {f"通道{i + 1}.csv": table([header, *packets[i::3]]) for i in range(3)}
    docs["规则.txt"] = (
        "三个馆容量 A13、B16、C11。每个家庭至多一笔活跃记录，状态分候补、占位、已确认。"
        "候补不限人数。占位和已确认都扣减馆容量。只分配整家，不拆分。\n"
        "先合并三个通道，完全相同的请求号只处理一次，按分钟升序，同分钟按请求号升序。每个自然分钟的最开始，"
        "先同时释放所有本分钟到期的占位，移出活跃名单，计超时。释放完统一补位一次，之后才处理当分钟请求。"
        "即使没有请求也必须处理到期。每一条请求后，在处理下一条之前都立即补位一次。\n"
        "补位按进入候补的先后从头到尾扫描一遍，每家按自己志愿从左到右选首个剩余容量足够的馆。"
        "无馆容纳则留在原位置，继续看后面的家庭。获得占位的家庭离开候补队列，恰好在获得占位的五分钟后到期。"
        "占位不自动换馆。候补不超时。\n"
        "报名只允许无活跃记录的家庭，按请求人数和志愿排到队尾。确认只对当前占位生效，改成已确认，不再超时。"
        "取消允许任意活跃状态，直接移除。改报仅允许候补或占位，先撤掉原记录再以新人数及志愿排到队尾，中间不补位。"
        "其他请求全部无效，不改变任何记录。确认、取消只看家庭的当前状态。退出后原家庭可以重新报名。\n"
        "统计时，成功获得占位的每一次都计一次发位，包含马上确认和后来超时的。"
        "改报或取消主动释放不算超时，超时和发位均按家庭次数而非人数计算。无效请求按去重后的条数算。"
    )
    columns = [
        "分钟",
        "A确认人数",
        "B确认人数",
        "C确认人数",
        "A占位人数",
        "B占位人数",
        "C占位人数",
        "候补家数",
        "队首",
        "累计发位",
        "累计超时",
        "累计无效",
    ]
    prompt = (
        "请重放三份通道 CSV 的家庭报名记录，规则见规则.txt。交付 waitlist.csv，按时间升序，"
        "从第0分钟开始每5分钟一个快照，直到第65分钟（两端都含）。快照取当分钟全部操作结束后。"
        "队首填当前候补首家的家庭编号，无人写 - 。所有数量和分钟写普通整数。表头为" + ",".join(columns) + "。"
    )
    active = {}
    waiting = []
    totals = [0, 0, 0]

    def fill(t):
        spare = limits.copy()
        for state, n, site, expire in active.values():
            if state != "候补":
                spare[site] -= n
        for g in waiting.copy():
            _, n, prefs, _ = active[g]
            chosen = next((k for k in prefs if spare[k] >= n), None)
            if chosen:
                active[g] = ("占位", n, chosen, t + 5)
                waiting.remove(g)
                spare[chosen] -= n
                totals[0] += 1

    expected = []
    for t in range(66):
        for g, entry in list(active.items()):
            if entry[3] == t:
                del active[g]
                totals[1] += 1
        fill(t)
        for minute, _, g, kind, n, prefs in events:
            if minute != t:
                continue
            state, size, site, _ = active.get(g, ("", 0, "", None))
            if (kind == "报名" and not state) or (kind == "改报" and state in ("候补", "占位")):
                if g in waiting:
                    waiting.remove(g)
                waiting.append(g)
                active[g] = ("候补", n, prefs, None)
            elif kind == "确认" and state == "占位":
                active[g] = ("已确认", size, site, None)
            elif kind == "取消" and state:
                del active[g]
                if g in waiting:
                    waiting.remove(g)
            else:
                totals[2] += 1
            fill(t)
        if t % 5 == 0:
            counts = [
                sum(n for state, n, k, _ in active.values() if state == label and k == site)
                for label in ("已确认", "占位")
                for site in halls
            ]
            expected.append(list(map(str, [t, *counts, len(waiting), waiting[0] if waiting else "-", *totals])))

    def grade(text):
        rows = parse(text)
        checks = {
            "快照结构": rows[:1] == [columns]
            and [r[:1] for r in rows[1:]] == [e[:1] for e in expected]
            and all(len(r) == 12 for r in rows)
        }
        for e in expected:
            found = [r for r in rows[1:] if r[:1] == e[:1]]
            for label, part in [
                ("确认", slice(1, 4)),
                ("占位", slice(4, 7)),
                ("候补", slice(7, 9)),
                ("累计", slice(9, 12)),
            ]:
                checks[f"{e[0]}/{label}"] = len(found) == 1 and found[0][part] == e[part]
        return checks

    return Problem(prompt, docs, "waitlist.csv", grade)


def witness(rng: random.Random) -> Problem:
    """八组观众复原首演顺序。每条证词单独定义，复合证词用其提及的实际真值。"""
    names = "ABCDEFGH"
    label = "".join(rng.sample(names, len(names)))
    wording = [
        "a 或 b 至少一位比 c 早。",
        "d 在 e 和 f 之间，不要求相邻。",
        "g 和 h 都没排在最前两位。",
        "如果 c 早于 e，那么 a 紧接在 d 后。",
        "b 和 f 正好隔着两位。",
        "h 之后上场的有奇数位。",
        "最先上场的四位中，a、d、g 恰有两位。",
        "e 在 c 后面，或第 2 条错了，或两者兼有。",
        "f 之前的人数不超过 a 之后的人数。",
        "h 跟 b 相邻和 g 早于 d，两件事恰好一件成立。",
        "a、c、e、g 当中第二个上场的是 e 或 g。",
        "第 1、6、10 条至少两条属实。",
        "e 早于 f 是 b 早于 a 的必要条件。",
        "d 到 h 的位次差的绝对值严格大于 c 到 f 的。",
        "紧跟在 g 之后上场的是 a、b 或 c 中的一位。",
        "第 3 条与第 12 条说法一真一假。",
        "b、c、d 三人中位次居中的那位，出现在全场前四位。",
        "g、a 两人之间的人数至少是 e、h 两人之间人数的两倍。",
        "d 的位次加上 f 的位次恰为 8 或 10。",
        "若第 7 条为假，第 15 条也为假。",
        "e 之前且在 b 之后上场的至少有两位。",
        "排在最前和最后的人中，有且只有一个来自 a、c、f。",
        "d 比 b 早，当且仅当 h 不比 g 早。",
        "第 5、13、18 条中错误的说法比正确的多。",
        "全场第三位与第六位里，至少有一个是 b、d、e 中的人。",
        "a、h 之中较晚的一位，仍比 c、g 中较晚的一位早。",
        "f 之前上场的人里，来自 a、b、e 的人数与来自 c、d、h 的人数相同。",
        "第 8 条和第 20 条同时为真，或第 16 条为假，允许两者兼有。",
        "将 a、b、g、h 按上场顺序列出后，b 和 h 并不相邻。",
        "d、e、f 中至少一位处于全场正中间的两个位置之一。",
        "在全场首四人中，a、c、e、g 的人数不少于 b、d、f、h 的人数。",
        "第 4、11、21、29 条恰有两条是错的。",
    ]

    def claims(order):
        a, b, c, d, e, f, g, h = [order.index(x) + 1 for x in label]
        q = [False, min(a, b) < c, min(e, f) < d < max(e, f), min(g, h) > 2, c > e or a == d + 1]
        q.extend([abs(b - f) == 3, (8 - h) % 2 == 1, sum(x <= 4 for x in (a, d, g)) == 2, e > c or not q[2]])
        q.extend([f <= 9 - a, (abs(h - b) == 1) != (g < d), sorted((a, c, e, g))[1] in (e, g)])
        q.extend([sum(q[i] for i in (1, 6, 10)) >= 2, b > a or e < f, abs(d - h) > abs(c - f), g + 1 in (a, b, c)])
        q.extend([q[3] != q[12], sorted((b, c, d))[1] <= 4, abs(g - a) - 1 >= 2 * (abs(e - h) - 1), d + f in (8, 10)])
        q.extend([q[7] or not q[15], e >= b + 3, sum(x in (1, 8) for x in (a, c, f)) == 1, (d < b) == (h > g)])
        q.extend([sum(q[i] for i in (5, 13, 18)) < 2, any(x in (3, 6) for x in (b, d, e)), max(a, h) < max(c, g)])
        q.extend([sum(x < f for x in (a, b, e)) == sum(x < f for x in (c, d, h)), (q[8] and q[20]) or not q[16]])
        q.extend(
            [
                any(min(b, h) < x < max(b, h) for x in (a, g)),
                any(x in (4, 5) for x in (d, e, f)),
                sum(x <= 4 for x in (a, c, e, g)) >= 2,
            ]
        )
        q.append(sum(q[i] for i in (4, 11, 21, 29)) == 2)
        return q[1:]

    people = str.maketrans("abcdefgh", label)
    packets = {
        f"访谈{i // 4 + 1}.txt": "\n".join(f"{j + 1:02} {wording[j].translate(people)}" for j in range(i, i + 4)) + "\n"
        for i in range(0, 32, 4)
    }
    worlds = []
    masks = [0] * 32
    for order in itertools.permutations(names):
        facts = claims(order)
        if sum(facts) != 16 or any(sum(facts[i : i + 4]) in (0, 4) for i in range(0, 32, 4)):
            continue
        for j, truth in enumerate(facts):
            if truth:
                masks[j] |= 1 << len(worlds)
        worlds.append("".join(order))
    universe = (1 << len(worlds)) - 1
    conditions = [("基础", universe)]
    pairs = list(itertools.combinations(range(32), 2))
    for x, y in rng.sample(pairs, 16):
        conditions.append((f"{x + 1:02}/{y + 1:02}", masks[x] ^ masks[y]))
    packets["核查.txt"] = "\n".join(k for k, _ in conditions) + "\n"
    columns = ["情景", "可行数", "最小序列", "最大序列", "必真", "必假", "双问", "最坏剩余", "平方和"]
    prompt = (
        "上场名单遗失。A 到 H 各上场一次，位次从 1 到 8。根据八份访谈重建可能的完整上场顺序。"
        "每份恰有四条陈述，每份至少一真、一假，全体32条恰好一半真的。提及其他陈述时使用被提及陈述的实际真假。"
        "如果 P 那么 Q 只在 P 真且 Q 假时错误。核查.txt 第一行是基础情景，其余每行是在基础上额外得知该行两条陈述恰好一真一假。各行独立。"
        "每个情景找出可行序列数、字典序最小及最大完整上场序列（按上场先后连写八个字母），并列出在该情景下必真、必假的陈述号。"
        "可再同时询问两条不同陈述的真实真假，允许任选全部32条中的两条。两问一并决定，不得按第一问的回复改变第二问。"
        "按照两条真假组合将可行序列分成四组，先最小化最大组序列数，再最小化四组序列数的平方和，再选编号对字典序最小的。"
        "交付 witness.csv，按照核查.txt 行序，情景列照抄该行。必真、必假、双问均使用两位陈述号升序，用 / 分隔，空集写 -。"
        "可行数、最坏剩余、平方和用普通十进制整数。表头为" + ",".join(columns) + "。"
    )

    def ids(values):
        return "/".join(f"{x + 1:02}" for x in values) or "-"

    def solve(key, pool):
        def metric(pair):
            x, y = pair
            a = pool & masks[x]
            b = pool ^ a
            bins = [(v & w).bit_count() for v in (a, b) for w in (masks[y], ~masks[y])]
            return max(bins), sum(z * z for z in bins), pair

        worst, squares, pair = min(map(metric, pairs))
        assert pool
        return [
            key,
            str(pool.bit_count()),
            worlds[(pool & -pool).bit_length() - 1],
            worlds[pool.bit_length() - 1],
            ids(i for i, v in enumerate(masks) if v & pool == pool),
            ids(i for i, v in enumerate(masks) if not v & pool),
            ids(pair),
            str(worst),
            str(squares),
        ]

    expected = [solve(*item) for item in conditions]
    return exact_rows(prompt, packets, "witness.csv", columns, expected)


def exact_rows(prompt: str, inputs: Files, output: str, columns: list[str], expected: list[list[str]]) -> Problem:
    def grade(text):
        rows = parse(text)
        checks = {
            "结构": rows[:1] == [columns]
            and [r[:1] for r in rows[1:]] == [e[:1] for e in expected]
            and all(len(r) == len(columns) for r in rows)
        }
        for e in expected:
            found = [r for r in rows[1:] if r[:1] == e[:1]]
            for j in range(1, len(columns)):
                checks[f"{e[0]}/{columns[j]}"] = len(found) == 1 and found[0][j : j + 1] == e[j : j + 1]
        return checks

    return Problem(prompt, inputs, output, grade)


def stock(rng: random.Random) -> Problem:
    """非预知决策。以十的幂统一缩放概率与期望，避免浮点误判平手。"""
    from functools import cache

    days = 5
    weather = "晴雨"
    forecast = {}
    conditions: list[list[str | int]] = [["日", "今天天气", "分支", "需求", "明天天气", "权重"]]
    for day in range(1, days + 1):
        for state in weather:
            options = []
            weights = rng.choice([(1, 3, 4, 2), (2, 2, 3, 3), (3, 3, 3, 1), (3, 2, 1, 4)])
            for j, (demand, next_state) in enumerate([(1, "晴"), (3, "雨"), (4, "晴"), (6, "雨")]):
                d = demand + rng.choice([-1, 0]) if demand < 4 else demand
                options.append((d, next_state, weights[j]))
                conditions.append([day, state, j + 1, d, next_state, weights[j]])
            forecast[day, state] = options
    starts: list[list[str | int]] = [["门店", "天气", "旧货", "到货", "常规余额", "昨日急调", "有预测券", "累计缺件"]]
    for i in range(12):
        starts.append(
            [
                f"K{i + 1:02}",
                rng.choice(weather),
                rng.randrange(4),
                rng.randrange(3),
                rng.randrange(5, 12),
                int(i % 4 == 0),
                int(i % 3 != 0),
                i % 2,
            ]
        )
    docs = {
        "需求.csv": table(conditions),
        "起点.csv": table(starts),
        "流程.txt": (
            "连续运营5日，第1天早晨状态见起点。各店各自独立，所有状态都可观测。金额以整数计。"
            "每天早晨手里有只剩今天有效的旧货、刚到的新货（到货），昨日是否急调、常规余额、天气和此前累计缺件数已知。"
            "每天按当天与天气选需求表的四行，概率均为该行权重除以10。只依赖当天与天气，当前分支决定当天需求和次日天气。\n"
            "早晨先决定是否用预测券，每店至多一张。若用，当即扣7元并看到当天具体分支，之后才下单。"
            "不用时必须先下单再得知当天分支。券只能看当天，用后消失，不用可留到以后，期末无价值。"
            "每天只下单一次，包含急调量 x 和常规量 y，必须为非负整数。\n"
            "急调当日立即作为新货到店，最多2件，昨天急调过则今天只能0。旧货、到货和急调之和不得超过6件。"
            "急调每件7元。常规每件3元，只要 y 大于0再收2元固定费，每日最多3件，且不得超过剩余常规余额，"
            "下单当日扣钱并消耗 y 个余额，次晨到货，第5天禁止常规订货。第1天的旧货和到货已付清，勿再扣。\n"
            "尽量满足当天需求，先售旧货再售新货，每件售10元。未满足需求不顺延，计入累计缺件，每缺一件罚4元。"
            "每天收摊时剩余旧货全部报废。新货留到次晨变旧货，若它们加次晨到货超过6，提前报废超出的旧货。"
            "第5天收摊所有剩货全部报废。无论哪种报废均每件扣1元，且只计一次。"
            "累计缺件只影响达标评估，不重扣以前的罚款。未达标也必须经营到第5天。"
        ),
        "评估.txt": (
            "在所有允许按已知信息动态决策的策略中，首先最大化第5天收摊时累计缺件不超过1的概率，"
            "再最大化五天期望净收益，最后最小化五天期望报废件数。后两项在所有分支上计算，不附带达标条件。"
            "仍并列则当前优先不用预测券，其次按 x 小、再 y 小优先。若用券，每个已知分支分别按此优先级选。"
            "必须先在可知信息下选动作，不能在未知当天分支时预选不同订单。"
            "当日一旦知道分支（包括购券预知），可以针对这个分支规划后面的决策。"
        ),
    }
    cols = ["门店", "达标概率", "期望净收益", "期望报废", "首日用券", "分支1", "分支2", "分支3", "分支4"]
    prompt = (
        "为12家独立门店制定五天最优备货策略。阅读流程.txt、评估.txt、需求.csv 和起点.csv。"
        "交付 stock.csv，按起点行序。前三项数值必须是精确最简分数，分母为1时只写整数。"
        "首日用券填是或否，分支列填首日订单，用 x/y 表示急调量和常规量（例如 0/0，不约分）。"
        "首日不用券时四列填相同订单。只提交首日决策与完整五天策略的三项指标。表头为" + ",".join(cols) + "。"
    )

    @cache
    def solve(day, sky, old, fresh, quota, blocked, ticket, miss):
        scale = 10 ** (days - day)
        actions = [
            (x, y)
            for x in range(1 if blocked else min(2, 6 - old - fresh) + 1)
            for y in range(1 if day == days else min(quota, 3) + 1)
        ]

        def advance(x, y, event, use):
            demand, tomorrow, _ = event
            new = fresh + x
            sold = min(demand, old + new)
            lost = demand - sold
            left_old = max(0, old - sold)
            remaining = new - max(sold - old, 0)
            carry = min(remaining, 6 - y) if day < days else 0
            waste = left_old + remaining - carry
            profit = 10 * sold - 4 * lost - waste - 7 * x - 3 * y - 2 * (y > 0) - 7 * use
            loss = min(2, miss + lost)
            if day == days:
                p, c, w = int(loss <= 1), 0, 0
            else:
                (p, c, w), _, _ = solve(day + 1, tomorrow, carry, y, quota - y, x > 0, ticket and not use, loss)
            return p, c + profit * scale, w - waste * scale

        events = forecast[day, sky]

        def combine(outcomes):
            return tuple(sum(e[2] * v for e, v in zip(events, vs, strict=True)) for vs in zip(*outcomes, strict=True))

        def blind(action):
            x, y = action
            return combine([advance(x, y, e, False) for e in events])

        action = max(actions, key=blind)
        base = blind(action)
        if ticket:
            # 购券动作在分支之外选择，订单在分支内选择。
            informed = [
                max([(advance(x, y, e, True), (x, y)) for x, y in actions], key=lambda pair: pair[0]) for e in events
            ]
            value = combine([v for v, _ in informed])
            if value > base:
                return value, "是", [a for _, a in informed]
        return base, "否", [action] * 4

    expected = []
    for shop, *initial in starts[1:]:
        (p, c, w), vote, orders = solve(1, *initial)
        expected.append(
            [str(shop), *[str(Fraction(v, 10**days)) for v in (p, c, -w)], vote, *[f"{x}/{y}" for x, y in orders]]
        )
    solve.cache_clear()
    return exact_rows(prompt, docs, "stock.csv", cols, expected)


TASKS = {
    f.__name__: f
    for f in (
        salon,
        folio,
        settlement,
        signals,
        digest,
        hubs,
        permissions,
        shortlist,
        board,
        waitlist,
        witness,
        stock,
    )
}


def build(case: str, seed: int) -> Problem:
    return TASKS[case](random.Random(f"{case}/{seed}"))
