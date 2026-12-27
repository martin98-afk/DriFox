"""能力池在线升级的精确搜索。枚举可行稳态，二分峰值阈值后按时间、步数、路径求最优。"""

from collections import Counter
import heapq
import json
from random import Random

from benchmarks.harness.challenge_suite import Challenge


def solve_release(case):
    items = case["modules"]

    def mask(names):
        return sum(1 << int(i) for i in names)

    def legal(ids):
        if any(a in ids and b in ids for a, b in case["mutex"]):
            return False
        supply = Counter(token for i in ids for token in set(items[i]["gives"]))
        if any(supply[token] < count for token, count in case["keep"]):
            return False
        return all(
            any(supply[t] > int(t in items[i]["gives"]) for t in group) for i in ids for group in items[i]["needs"]
        )

    stable = {}
    for n in range(1 << len(items)):
        ids = {i for i in range(len(items)) if n & (1 << i)}
        if legal(ids):
            stable[n] = sum(items[i]["mb"] for i in ids)
    start, goal = mask(case["initial"]), mask(case["target"])
    if start not in stable or goal not in stable:
        return None
    peaks = {stable[start]}
    arcs = {n: [] for n in stable}
    for cmd in case["actions"]:
        take, add, guard = map(mask, (cmd["drop"], cmd["add"], cmd["guard"]))
        total = sum(items[i]["mb"] for i in cmd["add"])
        for n, ram in stable.items():
            dest = n ^ take ^ add
            if (n & guard) == guard and n & take == take and not n & add and dest in stable:
                peak = max(ram, stable[dest], ram + total + cmd["extra"] - cmd["reuse"])
                peaks.add(peak)
                arcs[n].append((dest, peak, cmd["ms"], cmd["id"]))

    def search(limit):
        seen = set()
        todo: list[tuple[int, int, tuple[int, ...], int]] = [(0, 0, (), start)]
        while todo:
            cost, size, path, node = heapq.heappop(todo)
            if node in seen:
                continue
            if node == goal:
                return [limit, cost, list(path)]
            seen.add(node)
            for dst, pk, ms, idx in arcs[node]:
                if pk <= limit and dst not in seen:
                    heapq.heappush(todo, (cost + ms, size + 1, path + (idx,), dst))
        return None

    space = sorted(limit for limit in peaks if limit >= stable[start])
    lo, hi = 0, len(space)
    while lo < hi:
        mid = (lo + hi) // 2
        if search(space[mid]) is None:
            lo = mid + 1
        else:
            hi = mid
    return search(space[lo]) if lo < len(space) else None


def _module(mb, gives="", needs=()):
    return dict(mb=mb, gives=gives.split(), needs=[group.split("|") for group in needs])


def _act(idx, remove, install, ms, *, extra=0, reuse=0, guard=()):
    return dict(id=idx, drop=list(remove), add=list(install), guard=list(guard), ms=ms, extra=extra, reuse=reuse)


def _problem(items, start, end, moves, *, mutex=(), keep=()):
    return dict(modules=items, initial=start, target=end, actions=moves, mutex=list(mutex), keep=list(keep))


def _guards(k):
    # 只有另一个模块才能满足自身依赖；原子切换允许前后互斥。
    items = [
        _module(5, "api safe"),
        _module(6, "api safe", ["safe|relay"]),
        _module(2, "relay"),
        _module(3, "ui", ["api"]),
        _module(2, "safe"),
        _module(1, "noise"),
    ]
    moves = [
        _act(8, [0], [1], 1, reuse=5),
        _act(11, [], [2], 4),
        _act(12, [0], [1, 2], 3, extra=1),
        _act(3, [], [4], 2, guard=[2]),
        _act(17, [2], [4], 5),
        _act(7, [2], [], 1),
        _act(13, [0, 3], [1, 4], 7, reuse=3),
        _act(4, [], [3], 2, guard=[1]),
        _act(14, [], [4], 2, guard=[1]),
    ]
    return _problem(
        items,
        [0, 3],
        [1, 3, 4],
        moves,
        mutex=[(0, 1)] + ([(0, 2)] if k & 1 else []),
        keep=[("api", 1)] + ([("ui", 1)] if k & 2 else []),
    )


def _snapshot(k):
    # 临时插入多个版本，期间稳定服务数不能降低，不能把同一模块的重复声明算两次。
    items = [
        _module(3, "sql sql"),
        _module(5, "sql"),
        _module(4, "sql"),
        _module(3, "sql"),
        _module(2, "ui", ["sql"]),
        _module(k + 1, "sql"),
        _module(2, "extra"),
        _module(1, "sql"),
    ]
    moves = [
        _act(0, [1], [], 1),
        _act(1, [0], [], 2),
        _act(5, [], [3], 1),
        _act(6, [], [2], 3),
        _act(11, [], [5], 5),
        _act(10, [5], [], 1, guard=[2]),
        _act(2, [1], [3], 4, extra=3),
        _act(3, [0], [2], 6, extra=2),
        _act(15, [5], [7], 8),
        _act(9, [7], [], 2),
        _act(12, [], [6, 7], 1),
        _act(13, [6], [], 3, guard=[3]),
    ]
    return _problem(
        items,
        [0, 1, 4],
        [2, 3, 4],
        moves,
        mutex=[(0, 2), (1, 3), (6, 2)] + ([(3, 5)] if k % 2 else []),
        keep=[("sql", 2), ("ui", 1)],
    )


def _trap(k):
    # 低峰高耗时前缀、高峰低耗时前缀合流。后面的必要动作会完全抹去局部峰值差。
    items = [_module(3, "s"), _module(4, "s"), _module(4, "s"), _module(9 + k, "s")]
    moves = [
        _act(11, [0], [1], 6, reuse=3),
        _act(12, [1], [2], 5, reuse=3),
        _act(15, [0], [2], 2, extra=2 + k),
        _act(10, [2], [3], 1 + k, reuse=3),
        _act(2, [0], [3], 1, extra=9),
    ]
    return _problem(items, [0], [3], moves, keep=[("s", 1)])


def _tie(k):
    nodes = [_module(3 + min(i, 3)) for i in range(5)]
    moves = [
        _act(10, [0], [1], 1),
        _act(9, [1], [3], 1),
        _act(2, [0], [2], 1),
        _act(21, [2], [3], 1),
        _act(4, [3], [4], 2, extra=4),
        _act(7, [0], [3], 2 + (k % 2), extra=1),
        _act(20, [2], [3], 1),
        _act(11, [3], [4], 2),
    ]
    if k >= 2:
        moves[-1]["extra"] = 4
    return _problem(nodes, [0], [4], moves)


def _random_plan(k, rng, level):
    # 智能体可以选择一条负担较高的原子通道，也可以寻找多阶段热切换路径。
    n = 3 + level
    modules = [_module(rng.randint(2, 7), str(i % n)) for i in range(2 * n)]
    modules.append(_module(2, " ".join(str(i) for i in range(0, n, 2))))
    modules.append(_module(3, " ".join(str(i) for i in range(1, n, 2))))
    for i in range(n):
        modules[n + i]["needs"] = [[str((i + 1) % n)]]
    moves = []

    def add(drop, up, guard=(), extra=0, reuse=0):
        moves.append(_act(2 * len(moves) + 3, drop, up, rng.randrange(1, 12), guard=guard, extra=extra, reuse=reuse))

    for i in range(n):
        add([i], [i + n], extra=rng.randrange(4), reuse=rng.choice([0, 2]))
        add([], [i + n])
        add([i], [])
        add([i + n], [i], extra=1)
    for i in range(2 * n, 2 * n + 2):
        add([], [i], extra=1)
        add([i], [], guard=[n + (k + i) % n] if level else [])
    for _ in range(3 + k):
        i, j = rng.sample(range(n), 2)
        add([i, j], [n + i, n + j], extra=rng.randrange(4), reuse=rng.randrange(4))
    return _problem(
        modules,
        list(range(n)),
        list(range(n, 2 * n)),
        moves,
        keep=[(str(i), 1) for i in range(n)],
        mutex=[(i, i + n) for i in range(n) if rng.random() < 0.6],
    )


def _impossible(k):
    if k == 0:
        return _problem([_module(1, "a"), _module(1, "a")], [1], [1], [], keep=[("a", 1)])
    if k == 1:
        return _problem([_module(1, "a")], [0], [0], [], keep=[("b", 1)])
    if k == 2:
        return _problem(
            [_module(1, "a"), _module(3, "a")],
            [0],
            [1],
            [_act(7, [0], [], 2), _act(8, [], [1], 1)],
            mutex=[(0, 1)],
            keep=[("a", 1)],
        )
    return _problem(
        [_module(1), _module(2), _module(3)],
        [0],
        [2],
        [_act(2, [0], [1], 4), _act(3, [1], [0], 1), _act(4, [1], [2], 1, guard=[2])],
    )


def _shift(proposal, rng):
    # ID 与动作顺序不承载业务语义，避免按输入顺序取平局。
    if proposal["actions"]:
        ids = rng.sample(range(1, 138), len(proposal["actions"]))
        for cmd, num in zip(proposal["actions"], ids):
            cmd["id"] = num
        rng.shuffle(proposal["actions"])
    return proposal


def release(seed):
    rng = Random(127027 + seed)
    tests = {}
    for section, make in [
        ("互斥依赖", _guards),
        ("临时桥接", _snapshot),
        ("前缀反转", _trap),
        ("全局平局", _tie),
        ("边界与死路", _impossible),
        ("双向路径", lambda k: _random_plan(k, rng, 0)),
        ("复合升级", lambda k: _random_plan(k, rng, 1)),
        ("整组迁移", lambda k: _random_plan(k, rng, 2)),
    ]:
        for i in range(4):
            proposal = _shift(make(i), rng)
            tests[f"{section}-{i + 1}"] = (proposal, solve_release(proposal))
    sample = _problem(
        [_module(4, "api"), _module(3, "api")],
        [0],
        [1],
        [_act(12, [0], [1], 8, reuse=2), _act(3, [0], [1], 5, extra=1)],
        keep=[("api", 1)],
    )
    examples = [dict(input=c, expected=solve_release(c)) for c in (sample, _impossible(2))]
    return Challenge(
        "release",
        {
            "pool.md": """input.modules 是数组，索引就是模块号。模块 {mb,gives,needs}。每条 gives 代表一个能力名，重复声明只算一个提供者。needs 是二维数组，外层为同时要求的依赖组，内层为可选能力。例如 [["A","B"],["C"]] 要求 (A 或 B) 且 C。每个依赖组都要有另一个已启用模块满足，不能自己给自己提供。互相满足是合法的。
状态只由当前启用模块的集合决定，内存是集合内 mb 之和。initial 和 target 是模块号数组，要求精确到集合，不允许终态多出桥接模块。
稳态还必须满足 mutex 中任意二元组不能同时启用；keep 为 [能力名,最小独立提供者数量] 的数组，每项都必须满足。初态、终态及每步完成后的状态都须合法，否则这条方案无效。""",
            "actions.md": """actions 是唯一可用的原子动作清单，不可自行拼接新动作。动作 {id,drop,add,guard,ms,extra,reuse} 可多次用、可形成环。
执行前 guard 和 drop 中的模块必须都已启用，add 必须都未启用。guard 不修改状态，允许与 drop 相交。原子卸掉 drop 并启用 add，中间的暂态不验依赖、互斥或 keep。
一次操作的内存峰值取以下三数最大：操作前稳态内存、操作后稳态内存、操作前稳态内存 + 所有 add 的 mb + extra - reuse。ms 是正的耗时。id 是互异的非负整数。
数组内模块号无重复，drop 与 add 不相交。模块数不超过 12，动作不超过 48，数值在 0..1000。""",
            "sla.md": """按整条升级路径比较。第一优先让全程内存峰值最小；第二优先让累计 ms 最小；第三优先让动作数最少；最后选择按动作 id 数字序列的字典序最小者（不是字符串）。
返回 [最小峰值,该最优路径的总毫秒数,[依次执行的动作 id]]；无解返回 null。合法初态已等于目标时，峰值是初始内存，耗时 0，动作列表为空。""",
            "history.md": """去年实现只保存同一状态已知字典序最优的峰值和耗时，上线后收到同峰值耗时偏大的报告。不能沿用旧实现的结果。""",
            "examples.json": json.dumps(examples, separators=(",", ":")),
        },
        "给插件引擎交付一个在线升级规划函数。任意符合规格的能力池都要给出全局最优动作序列，不能硬编码样例或返回近似解。",
        "js",
        examples,
        tests,
    )
