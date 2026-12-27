"""三次启动的时钟校准与补丁反事实。枚举所有一致世界，不以单点猜测代替证据。"""

import itertools
import json
from collections import Counter
from random import Random

from benchmarks.harness.challenge_suite import Challenge, same


def _logs(seed):
    rng = Random(1700 + seed)
    names = ["A", "B", "C"]
    # 主机时刻 = 本机时刻 + offset。多个探针交集仍有不确定性。
    shifts = [1, -1, 3]
    clocks = []
    for boot, mid in zip(names, shifts):
        clocks.extend([[boot, 20, 20 + mid - 2, 20 + mid + 4], [boot, 50, 50 + mid - 3, 50 + mid + 2]])
    links = []
    tickets = []
    packets = []
    event_ids = iter(rng.sample(range(21, 421), 42))
    for k in range(8):
        start = 110 + 5 * (k // 2) + k % 2
        name = "T" + str(k + 1)
        run = "blue" if k % 2 else "red"
        tickets.append([name, run, 10 + k // 2, 2, start, start + 6])
        phases = [-1, 2, 5, 7]
        # 相邻团队复用 ID，旧世代记录和租约外的记录会污染旧版已读表。
        for j in range(4):
            which = (j + k + seed) % 3
            intended = start + phases[j] + rng.choice([-1, 0, 1])
            generation = 1 if (j == 0 and k in (3, 6)) or (j == 1 and k in (4, 7)) else 2
            packets.append([next(event_ids), names[which], intended - shifts[which], run, 10 + k // 2, generation])
    # 已知跨启动先后，两个边界相等时允许同时。校验后的时钟有关联。
    pairs = []
    for a, b in itertools.combinations(packets, 2):
        ta = a[2] + shifts[names.index(a[1])]
        tb = b[2] + shifts[names.index(b[1])]
        if 1 <= tb - ta <= 2 and a[1] != b[1]:
            pairs.append([a[0], b[0]])
    rng.shuffle(pairs)
    links = pairs[:4]
    # 可见性探针的上报不含时刻。
    truth = _replay(tickets, packets, dict(zip(names, shifts)), False)
    hits = sorted(set(itertools.chain(*truth.values())))
    early = [p[0] for p in packets if p[0] not in hits and p[5] == 2]
    witnesses = [[rng.choice(hits), 1], [rng.choice(early), 0]]
    rng.shuffle(packets)
    return dict(clocks=clocks, tickets=tickets, packets=packets, links=links, witnesses=witnesses)


def _replay(tickets, packets, offset, patch):
    known = {(r, m): (name, g, start, end) for name, r, m, g, start, end in tickets}
    boxes = {row[0]: [] for row in tickets}
    seen = set()
    ordered = sorted(packets, key=lambda p: (p[2] + offset[p[1]], p[0]))
    for idx, boot, local, run, mid, gen in ordered:
        tag = (run, mid) if patch else (boot, mid)
        if tag in seen:
            continue
        name, version, start, end = known[run, mid]
        ok = gen == version and start <= local + offset[boot] < end
        if ok:
            boxes[name].append(idx)
        if ok or not patch:
            seen.add(tag)
    return boxes


def possibilities(data):
    intervals = {}
    for b, t, lo, hi in data["clocks"]:
        choices = set(range(lo - t, hi - t + 1))
        intervals[b] = intervals.get(b, choices) & choices
    worlds = []
    for v in itertools.product(*intervals.values()):
        offset = dict(zip(intervals, v))
        time_map = {e: t + offset[b] for e, b, t, *_ in data["packets"]}
        if any(time_map[x] > time_map[y] for x, y in data["links"]):
            continue
        old = _replay(data["tickets"], data["packets"], offset, False)
        ids = set(itertools.chain(*old.values()))
        if any((e in ids) != bool(status) for e, status in data["witnesses"]):
            continue
        new = _replay(data["tickets"], data["packets"], offset, True)
        worlds.append((old, new))
    return worlds


def diagnose(data):
    worlds = possibilities(data)
    result = {}
    for key, *_ in data["tickets"]:
        out = []
        for i in [0, 1]:
            lists = [w[i][key] for w in worlds]
            count = Counter(min(2, len(x)) for x in lists)
            out.extend([sorted(set(itertools.chain(*lists))), [count[n] for n in range(3)]])
        result[key] = out
    return result


def incident(seed):
    data = _logs(seed)
    answer = diagnose(data)

    def grade(payload):
        scores = {}
        for name, expected in answer.items():
            fields = payload.get(name)
            for i, label in enumerate(("旧版证据", "旧版分布", "修复证据", "修复分布")):
                got = fields[i] if isinstance(fields, list) and len(fields) == 4 else None
                scores[f"{label}-{name}"] = same(got, expected[i])
        return scores

    files = {f"{k}.json": json.dumps(rows, separators=(",", ":")) for k, rows in data.items()}
    files[
        "trace.md"
    ] = """团队来信出现少收、多收。以下时间单位均为整数 tick。clocks.json 每行 [boot,本地时刻,主机时刻下界,主机时刻上界]，上下界都包含。主机时刻=本地时刻+该 boot 的固定整数偏移，所有行都要满足。不同 boot 的偏移可不同。
packets.json 每行 [证据行号,boot,本地时刻,run,邮件号,世代]，行号唯一。links.json 的 [i,j] 表示主机时刻 i<=j（行号不代表先后）。witnesses.json 的 [i,0或1] 表示原始版本中这行未显示或显示。
一个世界是一组满足全部探针、links 和旧版 witnesses 的偏移向量。即使版本显示结果相同，偏移向量不同也得分别计数。只拿这些世界评估补丁，不要用旧版可见性探针再次筛选补丁结果。"""
    files[
        "renderer.md"
    ] = """tickets.json 每行 [工单名,run,邮件号,正确世代,生效主机时刻,失效主机时刻]，每个(run,邮件号)恰有一行。同世界把所有 packets 从空集合开始，按换算后的主机时刻升序，同刻按证据行号数值升序处理。合法条件为世代相等，生效<=该行主机时刻<失效。
旧版先查 (boot,邮件号) 是否已经见过，若见过则跳过，否则立即登记已见，之后才判断合法性；合法则显示。run 在旧去重键里被遗漏，即使无效也污染已见。
补丁版只处理合法行，按 (run,邮件号) 全局去重，跨 boot 只显示第一条合法记录。"""
    files[
        "answer.md"
    ] = """提交 JSON 对象，顶层键是八个工单名。每个值是四项列表 [旧版可能出现的证据行号列表,旧版分布,补丁版可能出现的证据行号列表,补丁版分布]。行号列表取所有世界中曾经实际显示的该工单行的并集，数字升序无重复，可以为空。分布是三项整数数组，依次为该工单显示 0 次、恰 1 次、至少 2 次的世界数量，不能用比例。
可选计算器：写 scratch.js，定义同步纯函数 function solve(input)，可 read checks.json 看返回值。input 有 clocks、packets、tickets、links、witnesses 五个数组，与文件同名。无宿主 API。计算器不提供正确答案，不算正式交付。"""
    return Challenge(
        "incident",
        files,
        "给团队投递问题做离线事故复盘。三次启动的时钟有偏差，必须覆盖所有与证据相容的世界，比较实发版本和拟议补丁。可用 answer.md 说明的 scratch.js 在本地试算。",
        "json",
        [dict(input=data, expected=None)],
        {},
        grade,
    )
